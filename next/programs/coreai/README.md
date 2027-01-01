# Core AI on the Mac

Use an Apple silicon Mac with macOS 27 and Xcode 27. The first two commands need network access.
From the top of the repository, try the 4-bit Mac export of Qwen3 0.6B.

```sh
python3 next/releases.py fetch core-ai
python3 next/fetch.py qwen3-0.6b/coreai/qwen3_0_6b_4bit_dynamic.aimodel
python3 next/run.py --try core-ai --file qwen3-0.6b/coreai/qwen3_0_6b_4bit_dynamic.aimodel --processor gpu --task short-chat --limit 1200
python3 next/run.py --runtime core-ai --model qwen3-0.6b --processor gpu --task short-chat native-benchmark-1024x256 --replies 4 --launches 1 --limit 1200
python3 next/make.py --records mine/results --out mine/page
```

## What is installed

Xcode supplies the SDK. The Mac supplies the Core AI framework. The app links the
`CoreAILM` product of [apple/coreai-models](https://github.com/apple/coreai-models)
and imports `CoreAILanguageModels` and `Tokenizers` (ios/BenchmarkApp/project.yml
lines 45–49, 74–81, 282–283 and 297–298, CoreAIRuntime.swift lines 1–11).
The app's vendored checkout and the package here both use commit
`bd3c539540c1f9aa96675079b38810f51845653c`. See environment.lock.json lines
293–306 and ios/BenchmarkApp/scripts/release/release_common.sh lines 32–33.
The app stamps `git describe`, or the whole SHA for the release build
(ios/BenchmarkApp/scripts/stamp_engine_pins.sh lines 138–153).
The 0.2.0 build with the static inputs patch is historical.

The runner is ten commits past 1.0.0. The comparison tool watches both releases and
main (scripts/release_watch.py lines 276–280). Here `built_from.pinned` restricts
builds to the reviewed sets in [packages.jsonl](../../lists/packages.jsonl).
Add a line with a new tag or describe string, commit day and both revisions for
another checkout. The day of this checkout comes from docs/coreai-arm-v1.md lines 43–45.
The tokenizer dependency uses the 1.4.0 pin already resolved for MLX Swift.
The line holds the full SwiftPM lock. For a line without one, set `BENCH_SWIFT_RESOLVE=1` once:
the build saves the lock in mine/lists/packages.jsonl. Share that line.
The build checks both direct revisions, the saved transitive pins, target and executable version.

The plan and `--release` select the runner. `system_release` joins it on the page
with the record's `system` from `sw_vers` (next/places.py lines 306 and 386–400).
Newest considers runner version and distance from the tag first, then macOS version and build.
Changing macOS changes the version shown on the next measurement. It does not install an
old system or trigger a weekly runner update.

## Which folders

Pass the folder containing `metadata.json`, its referenced assets and tokenizer.
The Mac dashboard lists (ops/dashboard-v1/schedule.json lines 645–678 and
matrices/dashboard-{text-v1-mac-a,text-v1-mac-b,coreai-v1-mac}.cells) cover
Qwen3 0.6B, 1.7B, 4B and Gemma 4 E2B and E4B. The entries retain the IDs,
widths and graph identities in [files.jsonl](../../lists/files.jsonl).
The pins are for `main.mlirb` (models/public-files.tsv lines 22–27, 38, 299–303 and 377,
models/measured-files.json lines 136–137). The fetcher checks the graph, or its
source digest in `main.hash` for a staged compile, and hashes the entire folder for the plan
and record. This includes the Gemma PLE sidecar, metadata and tokenizer.

* **GPU** uses the dynamic Qwen exports. The public folders are the parents of the
  `.aimodel` directories, as in scripts/stage_mac.py lines 71–93 and 108–136.
  The 0.6B and 4B exports use `mlboydaisuke`'s `macos/` at the measured revisions.
  The 1.7B export is the public one of SoreGus. Another export, such as one in
  `macos-1.0.0/`, can be named with `--file`.
  The retired macOS 26 export has no listed width and is skipped by default.
* **NPU** uses the five local static exports at context 2048. Stage them under
  `~/.cache/edge-llm-bench/CoreAIModels/` with the names in scripts/bench_matrix_mac.sh
  lines 122–131 and 164–169. Apple's Qwen preset uses `--platform iOS` even on the
  Mac. Gemma uses Apple's `models/gemma4/export.py` with the PLE auxiliary asset.
  The older 1.0.0 static export of Qwen3 0.6B has its own local line.
  Re-exporting may change the bytes. Register a different bundle with
  `python3 next/add.py file FOLDER --model ID` and select its file ID.

The same stock loader handles both shapes, including for chat. This choice differs from
the old dashboard's forced variant and eight-token warmup for legacy GPU copies
(CoreAIRuntime.swift lines 379–417). The new Mac exports use the stock path already
(ModelCatalog.swift lines 2064–2069). A request checks the engine class printed on stderr.
StaticShapeEngine means the stock ANE path, CoreAIPipelinedEngine the GPU path.
This identifies the backend as in CoreAIRuntime.swift lines 99–109 and scripts/test_coreai_export.sh
lines 64–82. It cannot observe physical placement of each operation. Unknown or mismatched
engines fail the launch. Allow time for specialization on first use. Both processors get
an unmeasured one-token start before the measured launches.

## Clocks

The calls in [main.swift](Sources/main.swift) cite ios/BenchmarkApp/Sources/Runtimes/CoreAIRuntime.swift.
The engine supplies IDs and a stop reason. We time the stream in the driver.
Chat counts templated input IDs and every yielded ID, including EOS, which is hidden from the text.
Prefill runs from `generate` to the first ID. TTFT starts before the template and reset.
The separate text clock reports the first and last text, chunk count and end of call.
The old app used the first chunk for latency and divided the time after the first ID
into N tokens (BenchmarkRunner.swift lines 255–291, 355–371).
This driver uses the first ID for latency and N−1 steps for decode in both modes,
as required by next/lists/README.md. One token gives no decode speed.

Native uses the same seed-zero random IDs on each reset, waits 50 ms before reset,
and consumes the requested count without an EOS check. Its TTFT and call clock start at
`generate`. The first trial is reply 1, as in apple/YardstickCLI/Sources/Yardstick.swift
lines 938–954. The normal later-reply rules apply. Test offline with
`python3 -B next/test_coreai.py`.
