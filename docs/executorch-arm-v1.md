# ExecuTorch on Android and Mac — arm v1

For the Linux x86-64 XNNPACK programs in `linux-executorch-TAG`, see
[release packages](../releases/README.md#release-the-executorch-programs) and
[Linux nights](../next/lists/README.md#executorch).

## What the arm runs

ExecuTorch's own C++ runner for the model's family, built from the tagged source and
unpatched (official-sdk rule): `llama_main` (`examples/models/llama`, `TextLLMRunner`) for
Qwen 3, `gemma4_e2e_runner` (`examples/models/gemma4`) for Gemma 4, on the XNNPACK CPU
backend. On Android one runner process per run; on the Mac the runs of a cell share one ("Regime and disclosure" below). The runner is picked from the model
(`android/bench/parsers.py` `executorch_runner_for`), and the recipe.json beside the `.pte`
must name the same exporter; a cells row never names it.

The models are made with the ExecuTorch source tree's exporters and example recipes.
Some of these exports are available to download. See [Get the files](#get-the-files).
The arm id is `executorch-<backend>` on every platform
(`executorch-xnnpack`; `executorch-mlx` on the Mac has cells since 2026-10-08, see "GPU
delegates on the Mac"; `vulkan` / `qnn` on Android and `metal` / `coreml` on the Mac are reserved
names, nothing runs on them yet).

Cells: `matrices/dashboard-executorch-v1-android.cells`, `matrices/dashboard-executorch-v1-mac.cells`
(the dashboard model set: Qwen3 0.6B / 1.7B / 4B, Gemma 4 E2B / E4B × short-chat and the 1K text
task). Runners: `android/bench/run_cell.py --runtime executorch` (through
`android/bench/run_campaign.py`), `scripts/executorch_mac.py` (through
`scripts/bench_matrix_mac.sh`). The iPhone rows (`matrices/dashboard-executorch-v1-ios.cells`)
run in a second build of the iPhone app with ExecuTorch's Swift package linked (section "iPhone").

## Pins and artifact provenance

- Engine source: tag `v1.6.0` (`4776f71b6f0daa5dfc7d758d5836fc1cc0d40154`). The
  tree must sit in a directory named exactly `executorch` (v1.5.1 `CMakeLists.txt` stops
  otherwise, pytorch/executorch#6475). Registry: `environment.lock.json` `arms.executorch`
  (Mac runner sha256s) and `android/engine-pins.json` `executorch.v1.6.0` (Android).
- Android build (`android/scripts/build_executorch_llama_main.sh`): the llama README "Step 4",
  two CMake stages, NDK r28c, `android-23`, Release, XNNPACK with the optimized, quantized and
  LLM kernels, ET_LOG on through the posix PAL (stderr). One directory per backend:
  `android/bin/executorch-v1.6.0/` (XNNPACK) and `android/bin/executorch-v1.6.0-vulkan/`, each
  with `BUILD_INFO.json` and `SHA256SUMS`. The three XNNPACK runners are packaged as a release,
  [android-executorch-v1.6.0](https://github.com/john-rocky/edge-llm-bench/releases/tag/android-executorch-v1.6.0)
  (packed by `android/scripts/package_executorch_android.sh`), and the XNNPACK pins are that release's: unpack it into
  `android/bin/`, rename `executorch-v1.6.0-android-arm64-xnnpack/` to `executorch-v1.6.0/`, and replace an earlier build
  on the phone, which otherwise stamps `unknown`. Push a directory by hand, as the other engines are
  pushed: `adb shell mkdir -p /data/local/tmp/llmbench`, then
  `adb push android/bin/executorch-v1.6.0 /data/local/tmp/llmbench/`. The weekly lists run the bench's own
  `et_llama_passes` and `et_gemma4_passes` (`android/executorch/`), which that release does not hold: put them in the same
  directory first. The releases from v1.7.0 on hold them. The runner stamps
  `engineVersion` from the on-device binary's sha256 (`<runner>_sha256` for the XNNPACK build,
  `<runner>_<backend>_sha256` for another); an unmatched binary stamps `unknown (…)`.
  `gemma4_e2e_runner` is built for Android by the same script since 2026-10-08 (the tag's
  `examples/models/gemma4` runner sources with the CMake list under
  `scripts/executorch/gemma4_runner/`, the same tag and options as `llama_main`) and pinned
  beside it. The Android matrix driver is `android/scripts/executorch_matrix_android.sh`
  (one model per queued hold, the cells file's rows one at a time, the `.pte` pushed for
  the slot and removed after it; the phone's launch mask, hold files and campaign name come
  from its entry in `ops/dashboard-v1/schedule.json`, `--plan` prints them).
- The driver's skin gate: before each unit it reads `dumpsys thermalservice` and waits until the
  `SKIN` value of the "Current temperatures from HAL" block is at most `SKIN_MAX_C` (the sensor's
  first hot throttling threshold in the same dump minus 2.0 °C, 36.0 on the Galaxy S26; 36.0 when
  the dump has none), for up to `SKIN_WAIT` (900 s). A unit still above it is not started and the
  window goes back; three such windows in a row stop the driver. The "Cached temperatures" block
  holds the value of the HAL's last throttling-status change, not the temperature now (on the S26
  it reads 37.9 °C whenever the status is 0), so it is logged beside the current value and gates
  only with `SKIN_SOURCE=cached`. `<state_dir>/skin_gate.tsv` has one row per gate (both readings,
  the threshold, the seconds waited, the result). `LAUNCH_PROBES` (e.g. `3 10`) reads the whole
  thermal dump and every policy's `scaling_cur_freq` / `scaling_max_freq` that many seconds after
  each launch's adb shell starts (two adb shells per launch; the campaign's `LAUNCH_PROBES.txt`
  names the units that had them).
- Mac build (`scripts/executorch/build_llama_main_mac.sh`): `cmake --workflow --preset
  llm-release`, then `cmake --workflow --preset llama-release` in `examples/models/llama`
  (Release; ET_LOG compiled out; the preset also builds Core ML and the torchao kernels,
  XNNPACK with KleidiAI); `gemma4_e2e_runner` from `examples/models/gemma4` in the same
  `cmake-out`, built through `scripts/executorch/gemma4_runner` (the tree's own CMake file
  there compiles `e2e_runner.cpp` alone and stops on a missing header). `scripts/executorch/build_passes_mac.sh
  <cmake-out or cmake-out-mlx> <out>` makes the bench's programs that run several passes in one process
  (`et_llama_passes`, `et_gemma4_passes`; `android/executorch/`) against the libraries of a build that is already there.
  Copy them beside the runners; their sha256 are `et_llama_passes` and `et_gemma4_passes` in the `binaries` of the lock
  (`mac_et_llama_passes_sha256`, `mac_et_llama_passes_mlx_sha256` in `ops/beside-pins.json` for a newer version run beside the pin). Without them every run is a launch of
  the maker's program, and a Gemma 4 cell takes one run. Both runners are also a release,
  [macos-executorch-v1.6.0](https://github.com/john-rocky/edge-llm-bench/releases/tag/macos-executorch-v1.6.0)
  (packed by `scripts/executorch/package_executorch_mac.sh`; minimum macOS 27.0), and the Mac
  pins are that release's: unpack it and copy both runners to `.build/executorch-v1.6.0/` (or
  point `ET_MAC_RUNNER_DIR` at the unpacked directory); a runner of another build stamps
  `unknown` unless `BENCH_EXTRA_PINS` names it. `scripts/executorch_mac.py` stamps `engineVersion` from the binary's sha256
  against the lock.
- Export venv: CPython 3.12, `executorch==1.5.1` (PyPI wheel; its export sources are
  byte-identical to the v1.5.1 tree), `torch==2.14.0` (v1.5.1's `torch_pin.py`),
  `torchao==0.18.0`, `transformers==5.0.0rc1`.
- Qwen 3 (`scripts/executorch/export_qwen3.py`): the v1.5.1 tree's `convert_weights.py`, then
  `python -m executorch.extension.llm.export.export_llm --config
  examples/models/qwen3/config/qwen3_xnnpack_q8da4w.yaml` (unchanged) with `base.model_class`,
  `base.params`, `base.checkpoint` and `export.output_name`.
- Gemma 4: `examples/models/gemma4/export_gemma4.py --quantize 8da4w+emb8 --max_seq_len 2048
  --no-audio --no-vision [--variant e4b]` (text decoder only).
- Each `.pte` has a `<name>.recipe.json` beside it. Export scripts record the version, config,
  checkpoint, commands, file hashes and host. The fetch script writes the recipe facts from
  the file list. The runners check the model hash, tokenizer hash and recipe facts.

## Several passes in one process

`llama_main` and `gemma4_e2e_runner` make one timed pass per process (`llama_main --warmup` runs a full pass before it, prints
no numbers of that pass and cannot rest after it). For tasks whose second pass counts, `android/executorch/` has two programs:
`et_llama_passes` and `et_gemma4_passes`, the maker's `main()` with a loop around the library's `generate()` /
`generate_text()`. No line of ExecuTorch changes: `android/executorch/passes.cmake` adds each to the maker's own CMake project
beside the maker's program, from the same objects, options and libraries
(`ET_RUNNERS="et_llama_passes et_gemma4_passes" android/scripts/build_executorch_llama_main.sh`).

- `--passes N --rest S`: the prompt N times on the loaded model, S seconds apart. Each pass prints what the maker's program
  prints, between an `ET_PASS` and an `ET_PASS_END` line with the pass's times. With one pass the output is the maker's program's.
- The clock is the library's own in every pass. Qwen 3: the prompt from before its tokens are made to the first output token.
  Gemma 4: from just before the model runs over the prompt until its scores are there.
- Nothing of one pass is used by the next. Qwen 3: `TextLLMRunner::reset()` sets the position to 0, the prompt is run whole, and
  the library's log says for each pass how many positions it filled (`given pos_ P, num_prompt_tokens P`);
  `parsers.executorch_two_pass_results` flags a pass where the two differ. Gemma 4: `generate_text()` numbers its positions from
  0 and the decoder reads only the positions written so far. `Gemma4Runner::reset()` does nothing in v1.5.1 and v1.6.0:
  it calls `Module::load_method`, which returns at once for a loaded method.
- `--first_prompt_file` (a diagnostic) gives pass 1 another text.

## Recipes

| Cells `recipe=` | Runner | Record label (`model.quantization`) |
|---|---|---|
| `et1.5.1-xnnpack-8da4w-g128-emb8` | `llama_main` | 8da4w: int8 dynamic per-token asymmetric activations x int4 symmetric weights, group 128, HQQ scale-only (every Linear incl. lm_head); embedding int8 per-row (embedding_byte); fp32 compute and KV cache; own export, ExecuTorch 1.5.1 |
| `et1.5.1-xnnpack-8da4w-g32-emb4` | `llama_main` | 8da4w: int8 dynamic per-token asymmetric activations x int4 symmetric weights, group 32, HQQ scale-only (every Linear incl. lm_head); embedding int4, group 32; fp32 compute and KV cache; own export, ExecuTorch 1.5.1 |
| `et1.5.1-gemma4-xnnpack-8da4w-g128-emb8` | `gemma4_e2e_runner` | 8da4w+emb8 (export_gemma4.py): int8 dynamic activations x int4 weights, group 128, HQQ scale-only on the Linear layers (a Linear whose input width is not a multiple of 128 stays unquantized); embeddings int8 per-row; fp32 compute and KV cache; text decoder only; own export, ExecuTorch 1.5.1 |
| `et1.5.1-mlx-4w-g128-emb8` | `llama_main` (MLX build) | 4w: int4 symmetric weight-only, group 128, HQQ scale-only (every Linear incl. lm_head), fp32 activations; embedding int8 per-row (embedding_byte, outside the delegate); fp32 compute and KV cache; MLX delegate; own export, ExecuTorch 1.5.1 |
| `et1.5.1-mlx-4w-g64-bf16` | `llama_main` (MLX build) | 4w: int4 symmetric weight-only, group 64, HQQ scale-only (every Linear incl. lm_head); embedding bf16, not quantized, inside the delegate; bf16 compute and KV cache; MLX delegate; own export with ExecuTorch's LFM2 recipe (lfm2_mlx_4w.yaml) used on Qwen 3, ExecuTorch 1.5.1 |
| `et1.5.1-vulkan-8da4w-g128-emb8` | `llama_main` (Vulkan build) | 8da4w: int8 dynamic per-token asymmetric activations x int4 symmetric weights, group 128, HQQ scale-only (every Linear incl. lm_head); embedding int8 per-row (embedding_byte, outside the delegate); fp32 compute and KV cache; Vulkan delegate; own export, ExecuTorch 1.5.1 |

The labels state what the export code and its recipe.json establish (`parsers.EXECUTORCH_RECIPES`
lists the recipe.json facts each label is checked against). Qwen 3: the yaml sets no
`group_size`, and v1.5.1 `quantize.py` uses 128 for `8da4w` when none is given (export log
`block_size=(1, 128)`). For Qwen3 on MLX, v1.5.1 uses the BF16 settings from
`examples/models/lfm2/config/lfm2_mlx_4w.yaml`. The export sets Qwen3's
`get_bos_id` and `get_eos_ids` and a context of 2048. Gemma 4: `quant_utils.apply_linear_quantization` passes
group 128 and `skip_incompatible_shapes` to `extension/llm/export/quantize.py`, whose `8da4w` is torchao's
`Int8DynamicActivationIntxWeightConfig` with `hqq_scale_only`. The KV cache is allocated at
export for 2048 tokens on every run (`max_context_length` = 2048; Gemma 4 `--max_seq_len 2048`).

The export records are in [scripts/executorch/recipes](../scripts/executorch/recipes).
`<out>` and `<checkpoint>` stand for local folders. The iPhone
ran the same three Qwen 3 files for the CPU and checked their sizes. To export a file:

1. Make the export venv described above, and clone ExecuTorch at the tag `v1.5.1`.
2. Load the checkpoint into the Hugging Face cache, because the export scripts never download: `hf download HF_REPO --revision
   REVISION`, with `checkpoint.hf_repo` and `checkpoint.revision` from the recipe.json.
3. Run the export script with the values of the recipe.json. For Qwen 3 it is `scripts/executorch/export_qwen3.py`:
   `--model-class` = `model_class`, `--params` = `params_json_path`, `--config` = `config_yaml_path`, and one `--set` for each
   entry of `config_overrides`, if there are any. For Gemma 4 it is `scripts/executorch/export_gemma4.py`: `--variant` =
   `variant` and `--mode` = `exporter.mode`. Both take `--hf-repo` and `--revision` as in step 2, `--name` = the file's name
   without `.pte`, and four folders of your own: `--et-dir` (the clone), `--venv`, `--out-dir` and `--link-dir` (gets links to
   the finished files).

The export script writes a recipe.json beside the new `.pte`; `export_command` run alone does not. The pip package for Linux lacks
some files of the MLX backend. Four lines make them:
[HOW_MADE.md](https://huggingface.co/mlboydaisuke/edge-llm-bench-executorch/blob/main/Qwen3-0.6B/HOW_MADE.md) has them, in the section of the MLX file.
A file made on another machine can have another sha256. The three MLX files with groups of 64 were each made on two Linux
computers with the same sha256, in folders of the same names. In a folder of another name Qwen3 0.6B had the same weights
and another sha256. Qwen3 0.6B for the CPU, made again on Linux, has the same number of bytes and another sha256.

Staged exports read for this page:

| Model id | `.pte` sha256 | Checkpoint |
|---|---|---|
| `own-export/Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048` | `2517e337fbe6da0850a9bc1dfbe015690def3aedc362534429744735e9e110a3` | Qwen/Qwen3-0.6B `c1899de289a04d12100db370d81485cdf75e47ca` |
| `own-export/gemma-4-E2B-it-ET1.5.1-xnnpack-8da4w-emb8-ctx2048` | `f1db0147579216e39dad7c747ebc9331fb44b9165330805ee2bb12a1a213f384` | google/gemma-4-E2B-it `3e22461f65e89153144f8adb70e3b8c2cc9845a7` |
| `own-export/Qwen3-0.6B-ET1.5.1-mlx-4w-emb8-ctx2048` | `4d1777e5954e46fd129d7374db11797499b43395ede79dba83325d3f7930bd03` | Qwen/Qwen3-0.6B `c1899de289a04d12100db370d81485cdf75e47ca` |
| `own-export/Qwen3-0.6B-ET1.5.1-vulkan-8da4w-emb8-ctx2048` | `3b4bc033998c254ea797c0919e218509fec9a4bb989ff0d87d40263df0d1a0c2` | Qwen/Qwen3-0.6B `c1899de289a04d12100db370d81485cdf75e47ca` |

The Mac GPU lists use these Qwen3 files. The stem is the model id after `own-export/`.

| File | Bytes | SHA-256 |
|---|---:|---|
| `Qwen3-0.6B-ET1.5.1-mlx-4w-g64-bf16-ctx2048.pte` | 628,164,608 | `52113a3a591d0d6b80803eef467e3090f1edd0b59afbfab2acb772e7cbe1d02a` |
| `Qwen3-1.7B-ET1.5.1-mlx-4w-g64-bf16-ctx2048.pte` | 1,536,819,200 | `909f0e6d48ff2833be56f74ca9a84278954dd6fe54bada454ea4920f5e8aeb33` |
| `Qwen3-4B-ET1.5.1-mlx-4w-g64-bf16-ctx2048.pte` | 2,915,458,688 | `3bbca9c11d9d79faa8d3136ffec63bcc41a4bba6a8ebd0f2a4a621698f83e412` |

## Record fields and definitions

The runners are not patched: the numbers are each runner's own statistics, recomputed from
its own clock where it prints one. `provenance.definitions` carries the runner's definitions
verbatim; they differ between the two runners.

`llama_main` (`extension/llm/runner/stats.h`, the `PyTorchObserver` line):

```
prefill tok/s = prompt_tokens / (prompt_eval_end_ms - inference_start_ms) * 1000. The window opens before the runner tokenizes the prompt (TextLLMRunner::generate sets inference_start_ms, then encodes), so prefill includes tokenization.
TTFT ms = first_token_ms - inference_start_ms = the same window (first_token_ms is taken when prefill returns, before the first token is decoded to text).
decode tok/s = generated_tokens / (inference_end_ms - prompt_eval_end_ms) * 1000, generated_tokens = tokens of the decode loop; the reply has one more token, the one prefill sampled.
cold = one generation in a fresh llama_main process (no --warmup). warm = llama_main --warmup: one unmeasured generation of the same prompt and max_new_tokens in the same process, stats and KV position reset, the second generation measured.
Clock: integer milliseconds (extension/llm/runner/util.h time_in_ms).
```

`gemma4_e2e_runner` (`runner/gemma4_stats.h`, the "Gemma 4 Performance Report" on stderr):

```
prefill tok/s = prompt tokens / prefill ms * 1000, prefill = the one text_decoder forward over the prompt (Gemma4Runner::generate_text opens the window after it has tokenized the prompt, so prefill excludes tokenization).
TTFT ms = the same prefill window (Gemma4Stats::time_to_first_token_ms, text only).
decode tok/s = generated tokens / generation ms * 1000, generation = from after the first token is sampled from the prefill logits to the end of the decode loop (Gemma4Runner::decode_loop); generated tokens = every token of the reply, the prefill-sampled one included, so the window holds one forward pass fewer than the count.
cold = one generation in a fresh gemma4_e2e_runner process; the runner has no warmup option, so there is no warm regime.
Clock: std::chrono::steady_clock; the report prints ms with one decimal under 1 s and seconds with two decimals from 1 s on (10 ms resolution).
```

A pass of a launch of several (`conditions.passProgram` names the program) has the same definitions, with these lines in place of
the runner's on cold, warm and, for Gemma 4, the clock:

```
cold = pass 1 of an et_llama_passes process, the first after the model is loaded. warm = a later pass of that process: the whole prompt again on the loaded model, from an empty cache (android/executorch/passes.h). Every pass is measured.
questionToFirstTokenMS = from the generate call to the first token, the prompt's tokenization included.
```

```
cold = pass 1 of an et_gemma4_passes process, the first after the model is loaded. warm = a later pass of that process: the whole prompt again on the loaded model, from an empty cache (android/executorch/passes.h). Every pass is measured.
questionToFirstTokenMS = from the generate call to the first token, the prompt's tokenization included.
Clock: std::chrono::steady_clock; et_gemma4_passes prints the library's times unrounded, and those are taken.
```

| Field | Meaning |
|---|---|
| `runtime`, `engineVersion`, `engineArtifact` | `executorch-<backend>`; the tag whose pin holds the runner binary's sha256; the sha256 (Mac: `<runner> sha256:<hex>`) |
| `metrics.promptTokensPerSecond`, `decodeTokensPerSecond`, `firstTokenLatencyMS` | the definitions above; a rate whose window is 0 ms stays absent |
| `metrics.questionToFirstTokenMS` | launches of several passes: the generate call to the first token, tokenization included. Qwen 3: the window of `firstTokenLatencyMS`; Gemma 4: longer than it by the tokenizer and the pick of the first token |
| `metrics.promptTokenCount`, `generatedTokenCount` | the runner's counts (llama_main: the decode loop's, the reply has one more; gemma4_e2e_runner: the reply's) |
| `metrics.loadTimeSeconds` | the runner's model load, outside every rate's window |
| `metrics.memoryPeakResidentMB` | Mac: `os.wait4` ru_maxrss of the runner process / 2^20 (MiB, load included). Android: the larger of the sampler's VmHWM reads (`provenance.rssBasis`) and the runner's own peak, `memoryPeakEngineReportedMB` (llama_main: ru_maxrss at the end of generation; gemma4_e2e_runner: its largest VmRSS read per decode step) — a launch can end between two 0.5 s reads |
| `metrics.coldRun`, `conditions.warm` | run 1 of a Mac cell, an Android launch of one pass and the first of two passes: cold; Mac runs 2..N and the second pass of an Android launch (`conditions.countedPass`; `passProgram` names the program): warm |
| `conditions.contextTokens` / `contextBudget`, `contextSource` | 2048; Android llama_main: the runner's own log (`Metadata: get_max_context_len`), else the recipe.json (Gemma 4's `.pte` has no metadata method; its KV cache buffers were read as `[1, 1, 2048, …]` when the export was inspected) |
| `conditions.chatMode`, `thinkingPolicy` | llama_main: the prompt rendered once on the host with the model's chat template (HF `apply_chat_template(add_generation_prompt=True)`, template defaults: Qwen 3 thinks); gemma4_e2e_runner: the repository prompt as `--prompt`, the runner's built-in turn template, no thinking control |
| `conditions.cpuThreads`, `cpuThreadsPolicy` | Android: `--cpu_threads=4`, the count ExecuTorch's FAQ names for mobile CPUs, and `--cpu_threads=8` on the Galaxy S26, where 8 were faster in turns (`android/bench/phone_settings.py`; the stamp of these records ends in `+threads-4` or `+threads-8`), and the build logs the pool size: another one flags the run `cpu-threads-mismatch`. Mac: a row with `threads=N` passes `--cpu_threads N`; the record names the count, and its stamp ends in `+threads-N`. `ET_CPU_THREADS=<n>` passes a count too: the record names it, the stamp does not. Where a record names no count, none was passed: the engine's heuristic (cpuinfo `get_num_performant_cores`), which can choose more threads than the CPU mask allows. The Mac stock build logs nothing; a logging build of the same source read 16 on the M4 Max (it finds no slow core there) |
| `conditions.textCheck` | `android/bench/parsers.text_integrity` over the runner's text (llama_main: stdout after the prompt echo, cut before the stats line; gemma4_e2e_runner: stdout); a FAIL pools into no number |
| `conditions.protocolFlags` | `echo-mismatch`, `stats-rate-mismatch` (a printed rate the recomputation does not reproduce), `prompt-token-count-mismatch` (llama_main against the host tokenizer's count), `output-budget-exceeded`, `context-budget-exceeded`, `allocation-witness-mismatch`, `cpu-threads-mismatch`, and Android's `cpu-capped` |
| `provenance.statsLine` / `statsReport` | the runner's statistics verbatim |
| `provenance.recipe`, `recipeSha256`, `recipeAlias`, `promptFile`, `promptSha256`, `tokenizerSha256` | the inputs of the run |

## GPU delegates on the Mac (2026-10-08)

The record identifies the artifact's delegate and the runner binary. `scripts/executorch/pte_inspect.py`
shows the delegate id, call count and operators outside the delegate.

- **MLX** (`executorch-mlx`, Apple GPU). The Qwen3 lists use the LFM2 MLX YAML with
  Qwen3's model class, parameters, checkpoint and token IDs. It uses 4-bit weights in groups
  of 64. The BF16 token table, compute and KV cache are in the MLX delegate.
  With ExecuTorch 1.6.0 the 1K text took 12% less time on 0.6B and 11% less on 1.7B than with the older export, and
  the short chat was level ([trial](../results/trials/2026-12-27-executorch-lfm2-recipe-m4max-gpu/README.md)). 4B was not in it.
  The older Qwen3 MLX export used the XNNPACK YAML with MLX overrides, FP32 compute,
  4-bit weights in groups of 128 and an INT8 token table outside the delegate.
  The runner build uses
  `scripts/executorch/build_llama_main_mac_mlx.sh` (`cmake --preset mlx-release` into
  `cmake-out-mlx`, then `examples/models/llama` with the `llama-mlx` preset's cache; the MLX
  submodule at the tag's pin 1f8e74e3 = MLX v0.32.2, built by the delegate with
  `MLX_METAL_JIT=ON`), copied with `mlx.metallib` to `.build/executorch-v1.6.0-mlx/`; its
  sha256 is `arms.executorch.mac.backends.mlx` in `environment.lock.json`. The binary carries the
  `MLXBackend` id and no XNNPACK. With the JIT, a kernel outside the small metallib is compiled
  from source the first time a process uses it, inside run 1 (cold). The numbers are the same
  `llama_main` statistics (`PyTorchObserver`, the definitions above) and the same parser.
- **Metal** (`executorch-metal`): no route for Qwen 3 in v1.5.1. `export_llm` has no Metal
  backend (`backend.metal` stops at `ConfigKeyError: Key 'metal' not in 'BackendConfig'`); the
  tag's Metal LLM exporters are model-specific (`examples/models/qwen3_5_moe`, `voxtral*`,
  `whisper`, `parakeet`, …) or optimum-executorch's `--recipe metal`; and `llama_main` never
  links `metal_backend` (`examples/models/llama/CMakeLists.txt`; the Makefile has no
  `llama-metal`).
- **Vulkan** (`executorch-vulkan`, Android): exported on the Mac with `--set
  backend.xnnpack.enabled=false --set ++backend.vulkan.enabled=true`, the yaml's 8da4w as it
  is (the Linear layers become `et_vk.linear_dq8ca_q4gsw`). The `.pte`'s `forward` is one
  `VulkanBackend` call with `embedding_byte` outside. It runs on the Android Vulkan build
  (`android/bin/executorch-v1.6.0-vulkan/`), not on the Mac.
- Gemma 4: `export_gemma4.py` lowers to XNNPACK only. ExecuTorch does run Gemma 4 on MLX, with its
  own export script and Python runner (`backends/mlx/examples/llm`: `export_llm_hf`,
  `run_llm_hf`). This arm has not wired them, so the Mac MLX rows of Gemma 4 are excluded (the
  reason in the cells file, `gemma4-exporter-has-no-mlx-path`, speaks of `export_gemma4.py`).

## Get the files

Run the fetch script from the repository root. Pass the cells list you want to use.

```bash
python3 scripts/executorch/fetch_models.py --cells matrices/dashboard-executorch-v1-mac.cells
```

You can also pass a `.pte` filename or its name without the extension. With no names or
list, the script fetches all entries in [models/executorch-files.json](../models/executorch-files.json).
It checks each download's size and SHA-256 and writes the recipe beside the model in
`ET_MODEL_DIR`.
Use `--dry-run` to see the plan. Export any files it reports as unavailable using the
steps in [Recipes](#recipes).

## Inputs and staging

`ET_MODEL_DIR` (default `models/executorch`) holds, per model: `<name>.pte`,
`<name>.recipe.json`, the tokenizer the recipe.json names, and — for `llama_main` — the prompts
rendered with the model's chat template. For a fetched model, set `SOURCE_REPO` and
`SOURCE_REVISION` from its `made_from` entry in the file list. Get just the tokenizer
files. Set `NAME` to the `.pte` filename without its extension and use Python with
`transformers` installed.

```bash
SNAPSHOT=$(hf download "$SOURCE_REPO" config.json tokenizer.json tokenizer_config.json --revision "$SOURCE_REVISION")
python3 scripts/executorch/make_prompts.py --snapshot "$SNAPSHOT" --suffix chat \
  --out-dir "${ET_MODEL_DIR:-models/executorch}/$NAME.prompts"
```

For a local export, use `checkpoint.snapshot` from the recipe as `SNAPSHOT`. Native benchmark
rows use token IDs and skip this step. The runner checks the checkpoint revision in
`prompts.json` and the rendered prompt's SHA-256. On Android the `.pte`, the tokenizer and the rendered
prompt are pushed beside each other under `/data/local/tmp/llmbench/models/` (the prompt and the
tokenizer by sha256). The runner's stderr goes to a file of its own and is read after the launch:
one stream would put a log line into the text (`llama_main` logs right after printing the first
token). The stored log keeps it after `===ENGINE_STDERR===`.

## Regime and disclosure

- Mac: run 1 cold, runs 2..N warm; the Mac headline is warm. Where `environment.lock.json` pins `et_llama_passes` for the
  backend, the runs are the passes of one launch, as in the other Mac programs, each from an empty cache (harness stamp
  `+passes`). Where it does not, each run is a launch of `llama_main`, runs 2..N with `--warmup`: the prompt once,
  unmeasured, then the measured pass. With v1.5.1 that was so for every MLX row and for the XNNPACK records without
  `+passes`, so a difference between them and a `+passes` record of v1.6.0 is not the engine's alone. `gemma4_e2e_runner` has no warmup, so the Mac Gemma 4 rows are excluded with that
  reason; `et_gemma4_passes` makes several passes, is pinned too, and the rows can come back with it.
  Android: cold only, one fresh process per run.
  iPhone: run 1 cold (the model loads in the app process), runs 2..N warm in the same process,
  the runner's KV position reset before every run.
- The recipe label records the export method.
- Prefill includes tokenization with `llama_main` and excludes it with `gemma4_e2e_runner`.
- On Pixel 8a, `taskset f0` allows cores 4–7. Use `--cpu_threads=4` to avoid making extra workers compete for those cores. On this phone the list skips Qwen3-4B and Gemma 4 E4B (`exclude-on=pixel8a`) to limit memory pressure. All three scheduled Android phones skip Gemma 4 E4B on this list. Check older stamps for `+threads-4` before comparing thread counts.
- iPhone: the ExecuTorch 1.5.0 runtime (the newest release Swift package on 2026-10-08, when these
  rows were taken; 1.6.0 is out since 2026-11-12) runs the 1.5.1 exports;
  the prompt token count is the host tokenizer's, and the times are the adapter's wall clock.
- The weekly job runs the Mac rows since 2026-10-08 and the Android rows since 2026-12-20 (section "Weekly job");
  the iPhone rows are by-hand sittings.
- Name an ExecuTorch sitting `<date>-dashboard-executorch-…`: the dashboard page
  reads only campaigns whose name contains `dashboard`.

## iPhone

The app runs the staged exports through ExecuTorch's Swift `TextRunner`
(`extension/llm/apple/ExecuTorchLLM`, the binding over the C++ `TextLLMRunner` that `llama_main`
drives) on the XNNPACK delegate (`ios/BenchmarkApp/Sources/Runtimes/ExecuTorchRuntime.swift`).
Core AI and the ExecuTorch package cannot share the app target (both emit
`include/module.modulemap` into the products directory), so this arm is a second build of the
same app: `ios/BenchmarkApp/project-executorch.yml` is `project.yml` without Core AI and with the
ExecuTorch products; the target, scheme, bundle id and every other arm are `project.yml`'s. It
replaces the Core AI build on the phone for the sittings that run
`matrices/dashboard-executorch-v1-ios.cells`.

```bash
cd ios/BenchmarkApp && xcodegen generate --spec project-executorch.yml   # BenchmarkApp-executorch.xcodeproj
xcodebuild build -project BenchmarkApp-executorch.xcodeproj -scheme BenchmarkApp -configuration Release \
  -destination 'generic/platform=iOS' -derivedDataPath <dir> -skipPackagePluginValidation \
  -skipMacroValidation CODE_SIGNING_ALLOWED=NO    # unsigned compile check; the install is signed in Xcode
```

- Engine: ExecuTorch **1.5.0**. There is no 1.5.1 Swift package (no `swiftpm-1.5.1` branch); the
  project pins the head of `swiftpm-1.5.0` by revision (`56cc93a96d5f`, prebuilt xcframeworks
  fetched by the checksums in its `Package.swift`). Between the tags v1.5.0 and v1.5.1 no runtime,
  kernel, XNNPACK, program-format or LLM-runner source changed (Arm / Cortex-M / NXP backends,
  export passes, a threadpool getter). The build phase "Stamp engine pins" adds the `executorch`
  pin read from the resolved package, so records carry `engineVersion` `v1.5.0` and
  `engineArtifact` `executorch SwiftPM 56cc93a96d5f: executorch_llm-1.5.0.zip sha256:…` (the
  checksum of every zip the target links). The record's `runtime` is `executorch-xnnpack`.
- Linkage: the archives that register the backend, the kernels and the prim ops
  (`executorch`, `backend_xnnpack`, `kernels_llm`, `kernels_optimized`, `kernels_quantized`) are
  force-loaded, as the ExecuTorch iOS docs' "Linkage" section asks: with `-ObjC` alone none of
  their registrations links and every `.pte` fails at load.
- Prompt: the adapter renders Qwen 3's chat template for one user turn
  (`<|im_start|>user\n{prompt}<|im_end|>\n<|im_start|>assistant\n`, the template's defaults, so
  the model thinks), byte for byte the prompt the Mac and Android runners read from
  `<name>.prompts/<task>.chat.txt`.
- Prompt tokens: the binding reports no statistics. The count is the host tokenizer's for the
  rendered prompt (`prompts.json` `hostPromptTokens`: 19 short-chat, 1,338 for the 1K task), keyed
  in `ExecuTorchModelSpec` by the rendered prompt's sha256; a prompt not listed records 0 and no
  prefill rate. Every run prints `YARDSTICK_NOTE executorch template=… prompt_sha256=…
  prompt_tokens=… prompt_tokens_source=…` to the console the iPhone runner stores beside the
  records. The C++ runner also prints its `PyTorchObserver` statistics line to the app's stdout,
  so the same console holds the runner's own token counts and timestamps.
- Context: the KV cache is the export's 2048 tokens (`Config.sequenceLength` = 2048). The app
  records the cell's `context-tokens=` as the run's allocation, so every iPhone row names 2048.
- Gemma 4 is excluded (`exclude=gemma4-no-swift-runner-for-text_decoder-method`): its `.pte` has
  the one method `text_decoder` (three inputs, no metadata methods), which `TextRunner` cannot
  drive, and `gemma4_e2e_runner` has no Swift binding.

The adapter's numbers, beside the `llama_main` definitions above (adapter clock:
`CFAbsoluteTimeGetCurrent`, seconds as a double):

| | iPhone (`TextRunner`) | Mac / Android (`llama_main`) |
|---|---|---|
| prefill window | the `generate` call to the first token callback: tokenization, the prefill, the first sample and its decode to text | `inference_start_ms` to `prompt_eval_end_ms` (tokenization included) |
| prefill tok/s | host prompt tokens / that window | `prompt_tokens` / that window |
| TTFT | the harness's run start to the first streamed chunk | `first_token_ms - inference_start_ms` |
| decode window | the first token callback to `generate` returning | `prompt_eval_end_ms` to `inference_end_ms` |
| decode tokens | token callbacks - 1 (the decode loop; the reply has one more) | `generated_tokens` (the decode loop) |
| stop reason | `length` when the reply reaches the task budget | (the runner logs `Max new tokens N reached!`) |

### Side-load

The app reads side-loaded files from `Documents/models/executorch/<model id with "/" as "__">/`.
Copy a folder holding the `.pte` and its tokenizer, one per model, over USB. Name the
tokenizer copy `tokenizer.json` in that folder.

```bash
APP=com.example.CoreMLLLMChat DEV=<CoreDevice id>   # scripts/bench_matrix_iphone.sh's defaults
M=Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048     # then Qwen3-1.7B-…, Qwen3-4B-…
xcrun devicectl device copy to --device "$DEV" --domain-type appDataContainer \
  --domain-identifier "$APP" --source <folder with $M.pte and tokenizer.json> \
  --destination "Documents/models/executorch/own-export__$M"
```

The three models take about 4.2 GB of app storage (`.pte` 469 + 1,204 + 2,469 MB, `tokenizer.json`
11 MB each). Records are pulled by the iPhone runner as for every other arm
(`Documents/results`).

### Install (a person, Xcode)

1. Open `ios/BenchmarkApp/BenchmarkApp-executorch.xcodeproj` (after `ios/BenchmarkApp/scripts/bootstrap.sh` has filled `Vendored/`).
2. Target `BenchmarkApp`, Signing & Capabilities: the team, and the bundle id `com.example.CoreMLLLMChat` (the bench App ID).
3. The two increased-memory entitlements (`BenchmarkApp.entitlements`: increased-memory-limit, extended-virtual-addressing) must be granted by the profile.
4. Scheme `BenchmarkApp`, Run, Build Configuration `Release` (records state it as `device.buildConfiguration`); run it on the bench iPhone, which replaces the Core AI build.
5. Stage the models (above) before the sitting.

## Status

On which devices this arm is measured, and with how many models, stands in [`results/summary/README.md`](../results/summary/README.md#which-runtime-is-measured-on-which-device).
The first sittings are `results/raw/2026-10-08-dashboard-executorch-v1-*`. The smokes before them (on
the Mac, on the S26, and the Gemma 4 E2B run with `gemma4_e2e_runner`; `llama_main
--method_name text_decoder` exits 1 on that export) are not measurements. The runners' output of those smokes is
the parser fixture (`android/bench/testdata/executorch/`), and `android/bench/selftest.py` runs
the Android path end to end on it with no phone.

## Protocol row (`native-benchmark-<P>x<D>`, Android, Qwen 3)

`llama_main` takes a text prompt only: `TextLLMRunner::generate` encodes the string, and
`TextLLMRunner::prefill(std::vector<MultimodalInput>)` encodes text inputs and skips token inputs
(`extension/llm/runner/text_llm_runner.cpp`, v1.5.1 and v1.6.0). A forced-count row therefore runs
`et_native_bench` (`scripts/executorch/native_bench/`, our file, as `ortgenai_run` is for ONNX
Runtime GenAI): it builds the runner components `create_text_llm_runner` builds for `llama_main`
(`llm_runner_helper.cpp`: Module, metadata, EOS ids, IOManager, Sampler, TextDecoderRunner,
TextPrefiller, TextTokenGenerator, Stats), unchanged, and drives them as `TextLLMRunner::generate`
does, with token ids in place of the encoded prompt:

- P SplitMix64 token ids (seed 0) below the tokenizer's vocabulary size (`tokenizer->vocab_size()`; the generator is that of the Core AI
  and MLX native benchmarks) go into ONE `TextPrefiller::prefill` call: one forward over all P when the
  export has dynamic shape and P <= `get_max_seq_len` (the Qwen 3 exports here: 2048, so 1024 is one
  forward);
- the first token is sampled from the prefill logits (greedy), then `TextTokenGenerator::generate`
  runs D - 1 steps with `set_ignore_eos(true)`: only the count ends the decode;
- stdout carries `llama_main`'s stats line (`PyTorchObserver {json}`, its windows set where
  `TextLLMRunner::generate` sets them; the prefill window holds no tokenization, there being no text)
  and one `ET_NATIVE_BENCH_OK` line with the counts the run made (prefill tokens, calls, chunks and
  forwards, the token sampled from the prefill, decode steps, tokens generated, the export's shape).

`android/bench/parsers.py` `parse_et_native_bench` checks that line against the cell: a launch whose
prefill is not P (`prompt-token-count-mismatch`), whose tokens after the prompt are not D or whose
decode steps are not D - 1 (`decode-token-count-mismatch`), or whose prefill took more than one
forward (`prefill-not-one-forward`) keeps its record and log, flagged, out of every pool. The record's
`generatedTokenCount` is D (the prefill-sampled token included); the decode rate is the stats line's
(the D - 1 steps over their window), the prefill rate P over the prefill window. `conditions.nativeBenchmark`
holds the counts, the ids' head and the export's shape. Gemma 4 (`gemma4_e2e_runner`, its own method
layout) has no native row.

A cells line with `regime=warm` runs `et_native_warm --warmup`: the same prefill and the same number of steps once before the timed ones, in the
same process, as `model_benchmark -w 1` and `llama-bench` do before theirs. Both start at position 0 and prefill all P ids. The timed pass
prints what a run without `--warmup` prints; the first one is one line before it (`ET_NATIVE_BENCH_WARMUP`, from the same clock),
which the record keeps as `conditions.warmupIteration`. A launch without that line is flagged `warmup-iteration-missing`.
`et_native_warm` is what `et_native_bench.cpp` builds since it knows `--warmup`; `et_native_bench` in the pins is the build before,
which the cold rows keep. The changed program has a name of its own because no file of a folder on a phone is written over.

Build: `ET_RUNNERS=et_native_warm android/scripts/build_executorch_llama_main.sh` (a fourth stage
against the same stage-1 install); the pins are `et_native_bench_sha256` and `et_native_warm_sha256` of `android/engine-pins.json`
`executorch` `v1.6.0`, pushed by hand beside `llama_main` (`/data/local/tmp/llmbench/executorch-v1.6.0/`).
Cells: `matrices/native-benchmark-1024x256-v1.cells`.

## On cloud phones

With `"executorch": true` in its settings, the cloud week runs two files of [mlboydaisuke/edge-llm-bench-executorch](https://huggingface.co/mlboydaisuke/edge-llm-bench-executorch):
Qwen3-0.6B and Qwen3-1.7B with recipe `et1.5.1-xnnpack-8da4w-g32-emb4` (int8 dynamic activations x int4 weights in groups of 32,
embedding int4 in groups of 32). `./bench cloud-week` runs them with the forced-count program above, in turns with LiteRT-LM and
llama.cpp, on the CPU. Nothing has to lie on your computer:

- The runner comes from the release `android-executorch-v1.6.0` of this repository, checked against `releases/index.json` and
  `android/engine-pins.json`; the licence texts of the archive stay beside it.
- The `.pte` and its tokenizer go from the Hub into the bucket, checked by sha256 (`matrices/ddp-weekly-v1.files.json`). The record's
  model sha256 is the one read on the phone; `provenance.modelProvenance` names the public file.
- A row whose file or runner cannot be had is left out with the reason. The other rows go on.

Each launch is a first pass in a new process. The forced rows of LiteRT-LM and llama.cpp count a pass after a warm-up, so the page says
no order between them (methodology/fairness-rules.md, same-state-rule).

The two files keep a dynamic prompt length. The Qwen 3.5 exports of the same repository do not: they read a prompt token by token, which
`prefill-not-one-forward` refuses, so the week has no row for them.

## Run one cell

```bash
# Android (a phone with the runner pushed; BENCH_CPU_MASK per devices/*.md)
python3 android/bench/run_cell.py --runtime executorch --backend xnnpack \
  --model-id own-export/Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048 \
  --file Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte --recipe et1.5.1-xnnpack-8da4w-g128-emb8 \
  --task short-chat --runs 3 --out results/raw/<campaign>/app-path-android
# Mac
python3 scripts/executorch_mac.py --model-id own-export/Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048 \
  --file Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte --recipe et1.5.1-xnnpack-8da4w-g128-emb8 \
  --backend xnnpack --task short-chat --runs 4 --output results/raw/<campaign>/<cell>.jsonl
```

Add `--dry-run` to either to print the launch (command, binary, inputs) with no device call and
no run. Matrix rows go through `./bench matrix matrices/dashboard-executorch-v1-<platform>.cells`.

## Weekly job

The recurring job (`./bench dashboard-job`, `docs/dashboard-recurring-job-v1.md`) measures
`matrices/dashboard-text-v1.cells`, or its Android storage halves. The Mac's ExecuTorch rows are in
that file since 2026-10-08. The Android rows are a list of their own, `matrices/dashboard-executorch-v1-android.cells`, which the
job runs on the Galaxy S26, the Pixel 8a and the Pixel 11 Pro (`extra_cells` in `ops/dashboard-v1/schedule.json`). The iPhone rows
run by hand. A sitting with these rows needs:

- Android: the runner directory on the phone (`adb push android/bin/executorch-v1.6.0
  /data/local/tmp/llmbench/`, by hand and left there, as the other engines are). The job skips
  the list while a runner is missing. In a by-hand sitting such a cell waits its cooldown in every round, then stops before
  the launch (a `FAILURES.txt` line each time). `android/scripts/executorch_matrix_android.sh` removes that directory
  after its window even when it found it there, so a by-hand window between two sittings takes it
  away. Also: the `.pte` files with their recipe.json, tokenizer and rendered prompts under
  `ET_MODEL_DIR` of the checkout the job runs in (each cell pushes its `.pte`; the halves'
  `min_free_gb` has to count them).
- Mac: both runner builds in `.build/executorch-v1.6.0/` and `.build/executorch-v1.6.0-mlx/` of
  that checkout (or `ET_MAC_RUNNER_DIR`; a missing runner is a `SKIPPED` line, not a failure)
  and the `.pte` files under `ET_MODEL_DIR`. Loads from the external volume took 2-10 s longer
  at times; the load is outside every rate.
- `BENCH_SITTING=1` is not set by the job: it marks a by-hand sitting (with `ROUNDS=N`,
  `run_campaign.py`'s round mode). Its pin check before the first launch expects the tag's pin
  per runner and build since 2026-10-08 (now `v1.6.0`; `<runner>_sha256` for the XNNPACK build,
  `<runner>_<backend>_sha256` for another); until then every executorch cell stopped there with
  `PIN MISMATCH` (exit 5).
- iPhone: the job cannot run these rows. The bench app is one bundle id
  (`com.example.CoreMLLLMChat`); the ExecuTorch build of it replaces the Core AI build on the
  phone, because one app target cannot link both Swift packages (both emit
  `include/module.modulemap`), and the job never installs an app. So the ExecuTorch iPhone rows run only in a by-hand sitting
  while a person has that build installed. Whoever installs it holds the iPhone's hold file
  (`ops/dashboard-v1/schedule.json`, the phone's `hold`) until the Core AI build is back, so a
  weekly firing passes the phone over instead of measuring the weekly cells on a swapped app. Not
  built, a later option: a second app target with its own bundle id, so both builds stay
  installed side by side.
