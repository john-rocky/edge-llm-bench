# ONNX Runtime GenAI — arm v1

## What the arm runs

[ONNX Runtime GenAI](https://github.com/microsoft/onnxruntime-genai) (the
`onnxruntime-genai` runtime of the cells grammar) on the published GenAI folders
of `onnx-community/Qwen3-{0.6B,1.7B,4B}-ONNX`, the dashboard's two text tasks
(`short-chat`, budget 128; `long-context-1024-gen256`, budget 256) at
`context-tokens=2048`. Cells: `matrices/dashboard-ortgenai-v1.cells`.

| platform | arm (`runtime` in the records) | execution provider | driver |
|---|---|---|---|
| Mac | `onnxruntime-genai-cpu` | CPU EP | `scripts/ortgenai_mac.py` |
| Mac | `onnxruntime-genai-webgpu` | WebGPU plugin EP (`onnxruntime-ep-webgpu`, Dawn on Metal) | `scripts/ortgenai_mac.py` |
| Android | `onnxruntime-genai-cpu` | CPU EP | `android/bench/run_cell.py` + `ortgenai_run` |
| iPhone | `onnxruntime-genai-cpu` | CPU EP | the app's `ONNXRuntimeGenAIRuntime` (`scripts/bench_matrix_iphone.sh`) |

`backend=` is arm identity, as for LiteRT-LM. The regime is each platform's (see
"Regime" below): warm runs headline on the Mac, cold on Android. Gemma 4 E2B / E4B rows stay in
the cells file as `exclude=no-published-genai-model-official-builder-routes-gemma4-to-moe`:
no published GenAI folder for them, and the official model builder routes Gemma
4 to its MoE path (checked 2026-10-07).

Not run in v1: the Android and iPhone GPU / NPU. The release AAR and XCFramework
are CPU builds and the published folders are CPU, WebGPU and CUDA builds; no
published route for them was found (not verified beyond that check).

## Pins and sources

- Mac: PyPI `onnxruntime-genai==0.17.1` (commit 83de55a1), `onnxruntime==1.30.0`,
  `onnxruntime-ep-webgpu==0.4.0`, Python 3.14, in a private venv
  (`ORTGENAI_PYTHON`, default `~/.venvs/ortgenai-0.17.1/bin/python`; it also needs
  `huggingface_hub`, `onnx` and `jsonschema`). The driver refuses any other
  installed version and records every engine library's sha256
  (`provenance.engineLibraries`); `engineArtifact` = the GenAI dylib's sha256.
- Android: the release `onnxruntime-genai-android-0.17.0.aar`
  (`libonnxruntime-genai.so`, and `libmat.so`, the telemetry SDK it links) and
  Maven `com.microsoft.onnxruntime:onnxruntime-android:1.32.0` (1.30.0 before 2026-12-25)
  (`libonnxruntime.so`, which the AAR does not ship: GenAI dlopens it from
  `ORT_LIB_PATH`), both fetched by sha256 in `android/ortgenai/build_android.sh`,
  which also builds the harness driver `ortgenai_run` and the upstream
  `model_benchmark`. Pins: `android/engine-pins.json` "onnxruntime-genai"
  "0.17.0-ort1.32.0" — `ortgenai_run` and the three libraries are the witness; a library
  that is not the pin's stamps `unknown`. Device layout: `android/README.md`.
- The pinned `ortgenai_run` is built from main's `android/ortgenai/ortgenai_run.cpp` (`ortgenai_run_source_sha256`) by
  `android/ortgenai/build_android.sh` on a Linux host with NDK 29.0.13113456 (`ANDROID_NDK_HOME`; the script's default is the
  newest NDK installed), in the folder `ortgenai-0.17.0-p2-ort1.32.0` (`ortgenai-0.17.0-p2` with ONNX Runtime 1.30.0). Records of one pass a launch ran 4e74dad3…, the source of
  commit f44b573, in the folder `ortgenai`.
  On a Linux host the same NDK gives the same code and constants
  (`.text`, `.rodata`, `.data.rel.ro`); the file differs, among others in `.comment`.
- `ORTGENAI_ORT_VERSION` picks the ONNX Runtime the script fetches: 1.32.0 (the
  default and the pin, into `android/bin/ortgenai-0.17.0-p2-ort1.32.0/`) or 1.30.0 (the pin
  before, into `android/bin/ortgenai-0.17.0-p2/`). `ortgenai_run` and `model_benchmark` come
  out as the same bytes with either: they link GenAI's library only.
- iPhone: the release `onnxruntime-genai-ios-0.17.0.zip` (XCFramework; sha256 in
  `environment.lock.json`), vendored by `ios/BenchmarkApp/scripts/fetch_ortgenai_xcframework.sh`.
  The ios-arm64 framework is a dynamic library that carries ONNX Runtime — 1.26.0, as its
  `OrtGetApiBase` reports at run time (2026-10-08), where the Mac arm loads 1.30.0 and the Android arm 1.32.0 —
  and the 1DS telemetry SDK (no separate ORT library); `engineVersion` = "onnxruntime-genai 0.17.0 (release
  ios xcframework)", `engineArtifact` = the zip's and the ios-arm64 binary's sha256
  (`stamp_engine_pins.sh`). "iPhone" below.
- Models: each repo at its own commit "Add optimized models for ORT GenAI (#3)"
  (2026-04-20, authors Xenova and kvaishnavi):
  0.6B `da1453100cf3ff33ef56d17983fc7a8648706db6`, 1.7B
  `cc6a06a21d614e9b8e92a6adfab1074d4e7d2438`, 4B
  `98ddba15d05dede4435afb63f13280abcdbc2a48` (cells `revision=`). Folders:
  `onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128` (CPU) and
  `onnxruntime/webgpu/webgpu-int4-kld-block-32` (WebGPU); the 4B folders keep the
  weights in `model.onnx.data`. Only the folder a cell names is fetched
  (`snapshot_download` with that folder's pattern).

## Recipe

`model.quantization` is read from the folder's `model.onnx`, never typed:
`scripts/ortgenai_recipe.py` reads the MatMulNBits / GatherBlockQuantized
attributes (bits, block size, accuracy level), the dtypes of their scales and
zero points, the KV and logits dtypes and the folder's `config.json`
quantization block, and `--register` writes the label into
`models/ortgenai-recipes.json`, keyed by (model id, folder, `model.onnx`
sha256). Both drivers look the label up there and refuse a folder without an
entry, printing the command that registers it. Registered: the CPU and the
WebGPU folder of each of the 0.6B, 1.7B and 4B.

"int4" alone would be wrong (quant-label-rule): the 0.6B CPU folder has 197
MatMulNBits, 92 int4 and 105 int8 (per-layer int8 overrides as published),
block 128, asymmetric uint8 zero points, fp32 scales, accuracy_level 4, an int8
block-128 GatherBlockQuantized embedding, fp32 activations and KV; the WebGPU
folder 91 int4 / 106 int8, block 32, fp16 scales, an int8 block-32 embedding,
fp16 activations and KV. The two folders are different recipes, so the CPU and
WebGPU arms do not run the same weights.

## Regime

The arm runs the regime of the other arms on each platform
(`methodology/fairness-rules.md` cold-warm-split: a table that compares engines
holds the regime fixed).

- Mac: one engine process per cell, as `yardstick run --runs N`. It loads the
  model and the tokenizer once and generates the cell's `runs=` times (4 by
  default) from the same prompt, back to back (`--pause`, the runner's
  `ORTGENAI_PAUSE`, default 0), each generation on a new generator, so each run
  allocates its own KV cache. Run 1 is the process's first generation: `coldRun`
  true, `conditions.regime` "cold (first generation in the process)". Runs 2..N:
  `coldRun` false, "warm (generation k of N in one process)". The dashboards
  headline the median of the warm runs, as for every Mac arm; run 1 stays a
  record, reported apart. Every run's record carries its own prefill, TTFT,
  decode and memory (its own generation window) and `conditions.runIndex`;
  `firstEver` marks run 1 only. A run that fails stays a failed record; the runs
  after one that ended the engine process are not attempted (no record), as when
  a yardstick run throws.
- Android: every launch is a fresh `ortgenai_run` process, as for every Android arm
  (`methodology/android.md`). A text task makes two passes in it: the first is cold,
  the second is the one a number reads. `metrics.questionToFirstTokenMS` =
  `generator_ms` + `ttft_ms`: each pass makes its generator before the clock of
  `ttft_ms` starts. The prompt is cut into tokens once, before the first pass; that
  time is not in the record. A record without `conditions.countedPass`
  is of a launch with one pass, and cold.
- Several passes in one Android process: `ortgenai_run --passes N --rest S` runs the
  prompt N times on one loaded model, S seconds apart. Each pass makes its own
  generator after the rest and destroys it before the next one. The search state and
  the KV cache belong to the generator (v0.17.0 `src/generator/generators.cpp`,
  `Generator::Generator`) and the program hands every generator the whole prompt, so
  every pass computes all of it; what stays warm is the session. Without `--passes`
  the output is what it was. `parsers.ortgenai_two_pass_results` reads the passes and
  flags one that did not start from an empty cache. Checked on Linux with
  `--dump-logits`: the scores of pass 2 are byte for byte those of a fresh process, on
  the short chat and on the 1K text, also after a first pass on another text
  (`--first-prompt-file`).
- iPhone: as every iPhone arm, one app launch per cell (`--runs`, the runner's default 4):
  run 1 loads the model and is the process's first generation (cold), runs 2..N reuse the
  loaded model (warm), each on a new generator; the warm median headlines.

Until 2026-10-08 the Mac driver ran one process per run, so every Mac record is
cold: the 2026-10-07 smoke and wiring-smoke campaigns. Those records have no
warm run, so a Mac table reads their cells as "records without a decode figure".

## Timing and memory

The cut points of upstream `benchmark/c` `model_benchmark`, on every platform:
prefill tok/s = prompt tokens / the wall clock of `AppendTokenSequences`
(Python `append_tokens`); TTFT = that plus the first `GenerateNextToken` (a
greedy pick from the prefill logits), on the Mac until 2026-12-23: since then its
`firstTokenLatencyMS` is the iPhone app's clock, from the prompt's text to the first text
of the reply (chat template, tokenizer, generator creation, prefill, first pick, its text),
`conditions.firstTokenClock` says so, and the shorter span stays as `firstTokenEngineMS`; decode tok/s = (generated tokens − 1) /
the summed wall clock of the later `GenerateNextToken` calls. Generation stops
at EOS or the task's budget — no `min_length` (`model_benchmark` sets
`min_length` = prompt + generation length, a forced-length tool; the text-task
cells need a run that stops the way every other arm's does, hence the harness
driver `ortgenai_run` on Android). Greedy (`do_sample` false), the folder's
`chat_template.jinja` as one user turn, no system prompt (Qwen3 thinking on),
`max_length` = `context-tokens`. The definitions travel in every record
(`conditions.metricDefinitions`); stopReason `stop` = EOS, `length` = the budget.

Memory: on the Mac, the engine process's `phys_footprint` sampled every 100 ms
from the run's generator creation to its last token (high-water and median, MiB),
the Apple BenchmarkRunner basis; on Android, the runner's VmRSS /
VmHWM sampler of the engine process (`rssBasis`). Both folders set
`past_present_share_buffer`, so GenAI allocates the KV cache for the whole
`max_length` when the generator is created (zero-filled on the CPU): the memory
figures include a 2048-token KV cache whatever the prompt. On the Mac CPU 1K
cell, `max_length` 40960 (the folder's own default) instead of 2048 raised the
peak by 8,516 MiB, the computed size of the fp32 KV for the extra 38,912 tokens
(8,512 MiB) — which is why every row pins `context-tokens=2048`.

## Protocol row (`native-benchmark-<P>x<D>`, Android)

A `native-benchmark-1024x256` row (`matrices/native-benchmark-1024x256-v1.cells`) runs the engine's own
`model_benchmark` (upstream `benchmark/c` at v0.17.0, unchanged, built by `android/ortgenai/build_android.sh`
and pinned as `model_benchmark_sha256`; the witness stamps a record from it as it does from `ortgenai_run`):

```
model_benchmark -i <folder> -e cpu -l 1024 --use_random_tokens -g 256 -r 1 -w 0 -ml <context-tokens>
```

- Prefill: 1024 token ids drawn in [0, 99] (`--use_random_tokens`): no text, no tokenizer, no chat template and
  no earlier model run; appended in one `AppendTokenSequences` call.
- Decode: `GenerateNextToken` until prompt + 256 tokens; the tool sets `min_length` = prompt + generation, so EOS
  cannot end it. The first call picks from the prefill logits (no forward pass), the other 255 each run one.
- One measured iteration, no warmup, one process per run: every Android run is cold.
- `-ml` = `context-tokens` (2048): the KV allocation every ORT row pins.
- The pick is the folder's `genai_config.json` `search` block (the tool sets only `max_length` and `min_length`;
  the Qwen3 CPU folders: `do_sample` true, `top_k` 20, `top_p` 0.95, temperature 0.6); the record keeps it
  (`conditions.searchConfig`).

The record's counts are the tool's own lines (`android/bench/parsers.py` `parse_ortgenai_model_benchmark`):
`prompt tokens: 1024`, the `Prompt processing` block `n: 1 * 1024 token(s)` (one prefill call), `Token sampling`
`n: 1 * 1` and `Token generation` `n: 255 * 1` (256 generated). `conditions.nativeBenchmark` holds them; a run
whose counts are not the cell's is flagged `prompt-token-count-mismatch` / `decode-token-count-mismatch` /
`prefill-calls-not-one`, kept, and not counted. The rates are the tool's: prefill tok/s = its `Prompt processing`
tokens/s, decode tok/s = its `Token generation` tokens/s ((D - 1) / their summed wall clock), TTFT = the prefill call
+ the first pick (`conditions.metricDefinitions`). The tool prints no text; the row is a rate, not a text check.

Not wired: the Mac and iPhone protocol rows (`scripts/validate_cells.py` refuses them).

## Telemetry

The official builds ship the 1DS telemetry SDK, on by default — in the GenAI
library and, on the Mac, in the ONNX Runtime library and the WebGPU plugin as
well. `ORT_DISABLE_TELEMETRY=1` in the environment before the engine
initialises keeps the uploader, the events and the device id off for the
process; the drivers set it for every engine process and also call the API
switch (`disable_telemetry_events()` / `OgaSetTelemetryEnabled(false)`), and
`ortgenai_run` refuses to start without it. On the Mac, each record carries the
evidence: the engine process's socket fds every 100 ms (none) and the SDK's
store (`~/Library/Application Support/Microsoft/DeveloperTools/.onnxruntime/`)
before and after the run (unchanged); a run that changes either fails. On
Android, `conditions.engineSockets` counts the engine's sockets by kind (unix /
inet). The one telemetry-on comparison run (2026-10-07, evidence only) created
`onnxruntime-genai.db{,-shm,-wal}` in that store and appended to
`onnxruntime.db-wal`: a short process queues its events there, and the next
process that runs with telemetry on may send them. Any process that imports
`onnxruntime` without the variable counts as such a process, so
`scripts/ortgenai_mac.py` sets it for its own process before any import.

## Text check

A `long-context-*` run carries `conditions.textCheck` =
`android/bench/parsers.text_integrity` of its decoded text, the screen the
LiteRT-LM context-prompt launches carry; a short-chat run on the Mac or the iPhone is
screened like every Apple arm, by the runner's post-capture gate
(`cell_gate.degenerate` on `outputSample`). An Android record has no
`outputSample` (the Android runner fills it only for the ExecuTorch arm), and
`degenerate` does not judge a sample under 60 characters, an empty one included,
so the gate does not see an Android short-chat run's text: read the run's
`*.decoded.txt` (`provenance.decodedText`). The 2026-10-15 Pixel 8a short-chat
runs were read that way: each is on topic (the model's thinking about the
prompt, cut at the 128-token budget), and the three runs of a cell carry the
same text. The bar is the same for every arm and is not raised for this
one. A reader should know one thing it does not catch: on the CPU folder the
0.6B model's greedy 1K thinking ends in a loop of one or two sentences over its
last ~70 tokens (read on the Mac and on the Galaxy S26, 2026-10-07); the screen
passes it, so those cells are throughput figures whose text loops near the budget.

## WebGPU identity (Mac)

Each WebGPU record carries `model.device_type` WebGPU from the engine, the
plugin dylib among the process's loaded images (`provenance.onnxruntimeImages`)
and the Metal GPU time the engine process accrued during generation
(`metrics.gpuMillisecondsDuringGeneration`, IOKit per pid). ONNX Runtime's own
EP registration and node-placement lines need `ORTGENAI_ORT_VERBOSE_LOGGING=1`,
which logs every program launch (about 520 lines per token) and changes the
timing, so they are taken in separate identity runs (`--ort-verbose`), never in
a measured one: 340 of 346 nodes on the WebGPU EP, the attention-mask subgraph's
six on the CPU (2026-10-07).

## iPhone

**Build.** `ios/BenchmarkApp/scripts/fetch_ortgenai_xcframework.sh` (also step 1b of
`bootstrap.sh`) downloads the release zip, checks its sha256 against the pin and unpacks
`Vendored/onnxruntime-genai.xcframework` unchanged, with a sidecar tag ("<version> <zip sha256>")
that `stamp_engine_pins.sh` turns into the engine pin, and writes
`Vendored/onnxruntime-genai-module/module.modulemap`: the release ships its headers without a
module map, and its hyphenated name cannot be a framework module, so the map exposes
`ort_genai_c.h` as the Swift module `onnxruntime_genai` (`project.yml`, `SWIFT_INCLUDE_PATHS` of
the app target). The framework is linked and embedded in the iOS app only — the release has no
macOS slice, so the yardstick target does not compile the adapter — and without the module
`ONNXRuntimeGenAIRuntime.swift` compiles to a stub that reports the runtime unavailable. The
other arms in the same build are the pinned ones (LiteRT-LM v0.16.0, llama.cpp b8999, mlx-swift
60bd0d78), so a session's anchors (MLX and LiteRT-LM) run on the pins.

**Adapter** (`ios/BenchmarkApp/Sources/Runtimes/ONNXRuntimeGenAIRuntime.swift`, the C API):
`OgaCreateModel` on the folder (CPU EP, the folder's empty provider options; the model must
report device type CPU), `OgaCreateTokenizer`; per generation `OgaTokenizerApplyChatTemplate`
(the tokenizer's own template, one user turn, generation prompt on), `OgaTokenizerEncode`, a new
generator with `max_length` = the run's context budget and `do_sample` false, then
`AppendTokenSequences` and `GenerateNextToken` until `IsDone` or the budget, each token decoded
with a tokenizer stream (a final EOS is not text). No `OgaShutdown` between loads. The cut points
are the arm's; the iPhone record holds them in the app's fields:

| | iPhone (app) | Mac / Android drivers |
|---|---|---|
| prefill tok/s | prompt tokens / `AppendTokenSequences` (`promptTime`) | the same |
| decode tok/s | `generatedTokenCount` / `generateTime` = (N − 1) / the summed `GenerateNextToken` calls 2..N (the runner's division) | (N − 1) / the same sum |
| `generatedTokenCount` | N − 1, the decode loop's tokens (as the iPhone ExecuTorch adapter) | N, every picked token, a final EOS included |
| TTFT | the runner's wall clock: call start → first streamed text (chat template, tokenizer, generator creation with its KV allocation, prefill, first pick, its text) | Mac: the same since 2026-12-23; Android: `AppendTokenSequences` + the first `GenerateNextToken` |
| memory | the runner's `phys_footprint` from the end of the load to the last token (high-water and median), as every iPhone arm | Mac: the engine process's `phys_footprint` from generator creation; Android: VmRSS / VmHWM |
| stopReason | `stop` = EOS, `length` = the budget (a filled KV allocation also reads `length`; the console says `max_length`) | `stop` / `length` / `max_length` |

One difference from the other platforms' records of this arm: on the iPhone a record's
`generatedTokenCount` counts the tokens from the second on (the first is on the TTFT side), so it
reads one fewer than the Mac and Android records, which count every picked token.

The iPhone record has the app's fields only (no `conditions`): `metrics.contextTokensConfigured`
(2048), `modelRevision`, `model.quantization` (the registry's label, in the app catalog). The
rest goes to the console the runner keeps (`console_*.txt` in the campaign dir): every load prints
`YARDSTICK_NOTE ortgenai_load` (folder, commit, device type, the ONNX Runtime version the
framework carries, read from its `OrtGetApiBase`, EOS ids, `max_length`, threads = engine default,
the telemetry variable), every generation `YARDSTICK_NOTE ortgenai_run` (prompt and picked
tokens; generator, prefill, first-pick and decode ms; the engine-side TTFT; the stop word; the
templated prompt's sha256) and `YARDSTICK_NOTE ortgenai_text` (the decoded text, JSON).

**Models.** The app catalog (`ModelCatalog.onnxRuntimeGenAI`) names each CPU folder and the commit
it is fetched at (`ModelCatalog.onnxRuntimeGenAIRevisions`, the cells' `revision=`). The adapter
downloads that commit with HubClient into the app's hub cache (`Library/Caches/huggingface/hub`,
python layout; later loads read it without network) and points the cache's `refs/main` at it,
which is where the record's `modelRevision` is read from (as a sideload stage pins it). Not
"main": on 2026-10-07 the three repos' main moved to a commit that edits only the repo-root
`tokenizer_config.json` (the folders are byte-identical), and a row names the commit its files
came from.

**Telemetry.** The release framework links the 1DS SDK. GenAI reads `ORT_DISABLE_TELEMETRY` when
the first model is created (v0.17.0 `CreateModelWithTelemetry` → `GenAiTelemetry::Initialize`);
the adapter sets it in the process environment when the runtime is created (app start) and again
before every load, and calls `OgaSetTelemetryEnabled(false)` before the load.

**Install and run** (bundle id = the runner's `APP`, `com.example.CoreMLLLMChat`, the App ID that
carries the two increased-memory entitlements):

```bash
ios/BenchmarkApp/scripts/fetch_ortgenai_xcframework.sh
xcodebuild build -project ios/BenchmarkApp/BenchmarkApp.xcodeproj -scheme BenchmarkApp \
  -configuration Release -destination 'generic/platform=iOS' -derivedDataPath .build/dd-ios-ortgenai \
  -allowProvisioningUpdates -allowProvisioningDeviceRegistration \
  -skipPackagePluginValidation -skipMacroValidation \
  DEVELOPMENT_TEAM=<team> PRODUCT_BUNDLE_IDENTIFIER=com.example.CoreMLLLMChat
xcrun devicectl device install app --device <devicectl id> \
  .build/dd-ios-ortgenai/Build/Products/Release-iphoneos/BenchmarkApp.app
BENCH_UDID=<devicectl id> CAMPAIGN=<name> scripts/bench_matrix_iphone.sh run matrices/dashboard-ortgenai-v1.cells
```

The runner passes `backend=` to the app only for LiteRT-LM and finds an ORT cell's records by
their arm id (`onnxruntime-genai-cpu_<model>_<task>_*.json`). The bench phone's weekly job
measures whatever app is installed and installs nothing: after a sitting on this build, install
the phone's pinned build again.

## Run one cell

```bash
# Mac (the venv above); one cell of the cells file, or the whole Mac set
~/.venvs/ortgenai-0.17.1/bin/python scripts/ortgenai_mac.py --model-id onnx-community/Qwen3-0.6B-ONNX \
  --file onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128 \
  --revision da1453100cf3ff33ef56d17983fc7a8648706db6 --backend cpu --task short-chat \
  --context-tokens 2048 --runs 4 --output results/raw/<campaign>/<cell>.jsonl
./bench matrix matrices/dashboard-ortgenai-v1.cells --platform mac
scripts/bench_matrix_mac.sh run matrices/dashboard-ortgenai-v1.cells --dry-run   # the plan, no engine

# Android (runtime dir pushed per android/README.md)
BENCH_CPU_MASK= ./bench matrix matrices/dashboard-ortgenai-v1.cells --platform android

# a new folder: register its recipe first (reads model.onnx; the Hub commit for the note)
~/.venvs/ortgenai-0.17.1/bin/python scripts/ortgenai_recipe.py <folder in the HF cache> \
  --model-id onnx-community/Qwen3-1.7B-ONNX --folder onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128 \
  --revision cc6a06a21d614e9b8e92a6adfab1074d4e7d2438 --register
```

`ORTGENAI_SMOKE=<note>` stamps a Mac run as a smoke instead of a measurement;
`--dry-run` on the driver shows each run, the folder's cache state and its label.

Tuning runs (not dashboard cells): `--overlay '<JSON object>'` on the Mac driver
merges the object into the folder's `genai_config.json` (a dict merges key by key, any other
value replaces, e.g. `{"model": {"decoder": {"session_options": {"intra_op_num_threads": 12}}}}`
or a whole `provider_options` list) in a copy of the folder — every file an APFS clone of its
real file in a temporary dir, removed when the cell ends; the HF cache is never written — and
records it as `conditions.genaiConfigOverlay`, with `conditions.threads`,
`pastPresentShareBuffer` and `providerOptions` read from the config the engine loaded and
`model.quantization` still the folder's label. `--dry-run` with `--overlay` prints the copy's
`genai_config.json` diff. The driver stages the same copy (no overlay) for a folder whose
`model.onnx.data` sits behind links: the HF cache's snapshot entries link into its blob store,
and onnxruntime 1.30.0 refuses external data whose real path leaves the directory of
`model.onnx`'s ("External data path escapes model directory", the first 4B WebGPU captures of
2026-10-08). On the iPhone, `ORTGENAI_INTRA_OP_THREADS=<n>` in the launch environment
(`devicectl device process launch --environment-variables`) makes the adapter load a copy of the
folder in the app's `Library/Caches/ortgenai-threads/` with `intra_op_num_threads` = n; every
load prints GenAI's own count for the phone (min(max(1, processors / 2), 16), from
`activeProcessorCount`) and whether the folder sets one (`YARDSTICK_NOTE ortgenai_load`).
Neither the overlay nor the variable changes a dashboard row: the arm runs each folder as
published, at the engine's default threads.

## Android CPU prefill: the GQA flash path (2026-10-08)

On the Galaxy S26 the CPU EP's 1K prefill is 50 s for 1,338 tokens (26.6 tok/s)
against 362 tok/s on the 19-token short-chat prompt (records:
`results/raw/2026-10-07-ortgenai-{smoke,diag}-s26-android/`,
`results/raw/2026-10-08-ortgenai-l2probe-s26-android/`). Cause, measured on the
device: bionic's `sysconf(_SC_LEVEL2_CACHE_SIZE)` returns 0, the Android build of
ONNX Runtime 1.30.0 reads the L2 size only through that call (the cpuinfo
fallback of onnxruntime#29621 is compiled out under `__ANDROID__`), and the
`GroupQueryAttention` flash path sizes its tiles from that value, so the tiles
become 1 × 1 and the attention cost grows with the square of the prompt length
(93 % of a 1,024-token prefill in GQA). With
`ORT_GQA_DISABLE_FLASH_ATTENTION=1` the 1,024-token prefill takes 1.9 s instead
of 21.4 s. Reported upstream as
[microsoft/onnxruntime#33196](https://github.com/microsoft/onnxruntime/issues/33196)
(2026-10-08).

The dashboard rows keep the engine default (the flash path on): the arm is
measured as the released libraries behave (`official-sdk`), and the workaround
is a process environment variable, not a session option. A row measured with
the workaround would be a different arm and is not added. ONNX Runtime 1.31.0
(2026-10-09) and later carry the fix, and this arm runs 1.32.0 since 2026-12-25.
A 1K cell that was measured on 1.30.0 shows the speed of that release until it is
measured again, and says that this release reads a long prompt too slowly
(`known_low` in `scripts/render_leaderboard.py`).
A 50 s prefill at full load drops the CPU clock ceiling below the cpu-cap-rule
line within a few seconds; a run with a long input counts all the same
(`methodology/fairness-rules.md` §13).

Re-measured on 2026-10-09 with the upstream fix,
[microsoft/onnxruntime#33202](https://github.com/microsoft/onnxruntime/pull/33202)
(merged into main as `40a7167d`; in ONNX Runtime 1.31.0 of 2026-10-09 and
later): `libonnxruntime.so`
built from v1.30.0 plus the PR's commit, every other file of the runtime
directory the same bytes, each form beside the release library in one session
and one run. The 1,024-token prefill takes 2.2 s instead of 27.8 s, and the 1K
task's 1,338-token prefill 3.1 s instead of 41.2 s. With the fix the flash path
still prefills 11-19 % slower than with `ORT_GQA_DISABLE_FLASH_ATTENTION=1`, and
decodes 256 tokens at 55.5 tok/s against 23.9. Without flash, the two libraries
prefill within 2.5 % of each other and give bit-identical logits. Records:
`results/raw/2026-10-09-ortgenai-33202-rebench-s26-android/` (`summary.json`,
`logits_summary.json`; the raw logits stay out of the repo).

Since 2026-12-25 the Android arm runs ONNX Runtime 1.32.0 (released 2026-11-13), which holds this fix; 1.31.0 was the first
release with it. ONNX Runtime GenAI (0.17.0) and the two tools are the same files as before, and the engine still runs at its
defaults, without the variable. Rows measured before that day name 1.30.0 in their engine version and are measured again on
1.32.0. The Mac (1.30.0) and the iPhone (1.26.0, inside the release framework) are not changed by this.

## Status

On which devices this arm is measured, and with how many models, stands in [`results/summary/README.md`](../results/summary/README.md#which-runtime-is-measured-on-which-device).
Its first sittings, of 2026-10-08: the first iPhone 18 Pro
dashboard sitting is in (`results/raw/2026-10-08-dashboard-ortgenai-v1-iphone18pro-*-ios/`): the
six Qwen3 cells measured, the three 1K cells carrying the gate's flag after the runner's one retry
(0.6B SPREAD; 1.7B and 4B HOT, thermal state fair / serious). The first Galaxy S26 dashboard
sitting is in (`results/raw/2026-10-08-dashboard-ortgenai-v1-s26-*-android/`):
Qwen3 0.6B short-chat measured, Qwen3 1.7B short-chat counted under the
cpu-cap-rule line (its three runs' ceiling fell 12-14 %), the other four cells
without a valid run (ceiling down 19-58 %, the section above). The numbers before them are
smokes (the Mac 2026-10-07 runs and the wiring smoke, the Mac 2026-10-08 warm-regime smoke —
one engine process, run 1 cold and runs 2-4 warm — and the Galaxy S26 driver smoke), not
dashboard measurements.
Open: the Mac and iPhone protocol rows (the Android row: "Protocol row"
above); `streamed_bytes` for the six folders
in `models/artifact-bytes.json` (the int8 embedding table is gathered per token,
not streamed, and is still counted, so this arm's bandwidth column reads high).
In the weekly set since 2026-10-09: the Mac's 12 Qwen3 cells, the Galaxy S26's
two Qwen3 short-chat cells (its other cells stay by-hand under the cpu-cap-rule) and the iPhone 18
Pro's six Qwen3 cells (its pinned app build carries the adapter since that day) —
`docs/dashboard-cells-v1.md`, "ONNX Runtime GenAI arm in the weekly set".
