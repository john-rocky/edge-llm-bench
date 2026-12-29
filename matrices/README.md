# Matrix cell files

Each line defines one benchmark configuration. The platform runners (Mac, iPhone, Android, Windows)
and regression tools read the same format, which replaced `scripts/cells_*.txt`.

## Grammar

```
<platform> <runtime> <model-id> <task> [key=value ...]
```

- Whitespace-separated, `#` starts a comment, blank lines ignored.
- `platform`: `ios` | `mac` | `android` | `windows` | `linux`. Runners filter to their own platform and
  ignore the rest, so one file can describe a cross-platform matrix. `windows` rows run through
  `scripts/windows_ssh_executor.py` (`windows/README.md`), not through `./bench matrix`.
- `runtime`: a `RuntimeKind` raw value (`mlx-swift`, `llama.cpp`, `litert-lm`,
  `core-ai`, `cactus`, `coreml-llm`, `executorch`, `anemll`, `apple-fm`),
  `mlx-lm` or `mlx-vlm` (Mac), `litert` (Mac and Android TTS), `uzu` (Mac, `docs/uzu-arm-v1.md`), or
  `onnxruntime-genai` (ONNX Runtime GenAI on a published GenAI folder:
  `scripts/ortgenai_mac.py` on the Mac, `android/bench/run_cell.py` on Android;
  every row names `backend=`, `file=`, `revision=` and `context-tokens=`;
  `docs/ortgenai-arm-v1.md`).
  `executorch` rows (android / mac) run ExecuTorch's own runner of the model's family on an
  own export: `backend=` the delegate (arm `executorch-<backend>`), `local=1 file=<name>.pte`
  under `ET_MODEL_DIR`, `recipe=<alias>` the quantization label; `docs/executorch-arm-v1.md`.
- `model-id`: catalog id (usually the HF repo id; side-loaded ids like
  `litert-local/...` need `local=1`).
- `task`: a `BenchmarkTask` id (`short-chat`, `long-context-1024-gen256`, ...),
  `native-benchmark-<P>x<D>` for engine-native synthetic benchmarks, or an
  `asr-rtf-<set>` speech-recognition real-time-factor task (mac / android / ios
  `litert-lm` rows; needs `backend=` and `file=`; `docs/asr-rtf-v1.md`).
  `vl-<prompt>-<image set>-gen<N>` vision-language response-time task (mac / android
  `litert-lm` rows; needs `backend=` and `file=`; `docs/vl-response-v1.md`).
  `tts-rtf-<text set>` text-to-speech real-time-factor task (mac / android `litert`
  rows in v1 — the model's public LiteRT pipeline: the Python sample on the Mac, the
  sample's own app on a phone; needs `file=`; an android row may add
  `recipe=mtp-folded-int8-codec-split` for the repo's fast graphs; `docs/tts-rtf-v1.md`).
  The four [`short-chat-…-gen256` questions](../prompts/text-kinds.md) are for rows with and without a helper model. Each allows 256 reply tokens. A plain row needs a pair for the same question in the list, unless the Mac program runs all six questions on that file (`rows --plain`).

## Options (trailing `key=value`, any order)

| key | meaning |
|---|---|
| `beside=<tag>` | a newer release measured beside the pinned line in the same session, with a slot of its own ([docs/dashboard-cells-v1.md](../docs/dashboard-cells-v1.md), "A newer release beside the pinned row"). On the Mac a `litert-lm`, `llama.cpp` or `mlx-swift` line with it stands right after its pinned line and runs a second program (`./bench setup mac --beside <tag>`, for MLX Swift `python3 scripts/build_mac_beside.py <version> --register`) |
| `runs=N` | how often the row runs. On Android and Windows these are launches (3 when nothing is said), on a Mac and an iPhone the passes of one launch (4 when nothing is said, 3 on the iPhones of `./bench cloud-week`). MLX's Python packages and `llama-server` make one pass more on a Mac, a first one that does not count |
| `context-tokens=N` | forwarded to the harness `--context-tokens` |
| `max-tokens=N` | forwarded to the harness `--max-tokens` |
| `turns=<label>` | Adjacent Mac rows with the same label and task run forwards and backwards (A B C C B A). Each row keeps both launches in one file. The retry gate stays off for these rows. |
| `cooldown=S` | seconds of cooldown BEFORE this cell (default: runner's `BASE_COOLDOWN`). On Android the row that runs right after this one rests at least as long too |
| `anchor=1` | reference benchmark that runs first in each set. The recurring job admits or refuses the session by it |
| `first=1` | Android: this row runs before the others in every round. Without it every second round of a list runs backwards, so that no arm always follows the same other arm |
| `exclude=<slug>` | structurally impossible / known-fail cell. Runners skip it; the leaderboard renders it as `— (<slug>)`. Keeping the row is deliberate (fairness rule: failed runs stay in the table) |
| `manual=1` | never run by automated runners (energy cells: the unplug discipline is a human step). `energy` task REQUIRES this flag |
| `local=1` | model is side-loaded, not in the HF catalog — catalog preflight skips it |
| `file=<name>` | artifact filename inside the HF repo (Android GGUF cells: which quant file to fetch/push; `onnxruntime-genai`: the GenAI folder's path in the repo, e.g. `onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128`) |
| `revision=<sha>` | The 40-hex Hub commit for an `onnxruntime-genai` Hub folder or a Mac `litert-lm backend=npu` file. Required in both cases. The Mac capture filename includes a hash of `file=` and `revision=`. |
| `backend=<b>` | engine backend for runtimes that expose one (Android litert-lm: `cpu` \| `gpu`; Mac litert-lm: `npu` selects `scripts/litertlm_npu_mac.py` and stamps `litert-lm-npu`, `cpu` and `gpu` go to `yardstick --litert-backend`, `cpu` rows stamp `runtime: litert-lm-cpu`; iOS llama.cpp native-benchmark rows: `cpu` \| `gpu`, forwarded as `--llama-backend`, with records stamped `llama.cpp-cpu` for CPU and `llama.cpp` for Metal, the default; iOS mlx-swift uses the app's backend selection; `onnxruntime-genai`: `cpu` \| `webgpu` on the Mac, `cpu` on Android and iOS, the execution provider — records `onnxruntime-genai-<backend>`; `core-ai`: `ane` on mac / ios rows of a stock id (`core-ai/<model>-stock-ctx<N>`, Apple's exports on the stock path) and only there, arm identity — records `core-ai-ane`, nothing is passed to the runtime; `docs/coreai-arm-v1.md`). The Mac runner keys the capture file on `backend=` and `context-tokens=`, so one cell at two allocations is two files |
| `native-prompt=text` | LiteRT-LM `native-benchmark-PxD` only. Give LiteRT-LM the matching long-context text repeated to at least 2P words. It cuts the text to P tokens. Omit for the original fill. A mixture of experts reads the fill faster than a text, so its rows need the option, and `scripts/validate_cells.py` warns without it. Update yardstick or BenchmarkApp if the runner refuses the row. |
| `mlx-native-step=package` or `mlx-native-step=<n>` | Mac and iPhone `mlx-swift` native benchmarks use the package's own prompt step by default. A trial can request 1 to 1023 tokens. |
| `sampler=file\|top1` | On Mac and iPhone LiteRT-LM text and forced benchmark rows using the CPU or GPU, `file` uses the model's sampler and `top1` takes the most likely token. |
| `drafter=on\|off\|adaptive` | Android `litert-lm` / `llama.cpp` and Mac `litert-lm` / `mlx-swift` / `mlx-vlm` / `llama.cpp` text rows: the same row twice, with and without a small helper model that guesses the next tokens for the large one to check (speculative decoding, MTP). Both rows stand in one file. Pair `off` with `on`, or with `adaptive` on LiteRT-LM v0.19.0 or later, where the program decides when to use the helper. The [LiteRT-LM guide](https://developers.google.com/edge/litert-lm/cli/usage#mtp) recommends `on` on GPUs. Use `adaptive` for a file whose own page recommends it. The list check refuses a single half, a task with forced token counts, an engine build without the switch and a file that holds no helper model (`models/drafters.json`, written by `scripts/drafters.py`). Both take the likeliest token each time (LiteRT-LM `--sampler_top_k=1`, llama.cpp `--temp 0`, MLX Swift `temperature: 0`, mlx-vlm `temperature=0`). The records' runtime ends in `-drafter-on`, `-drafter-off` or `-drafter-adaptive`, so none of them is pooled or ranked with the row without the word. An `on` run whose log does not show the helper model at work counts nowhere. Why the other runtimes have no such row: `NO_DRAFTER` in `scripts/validate_cells.py`. On Mac, get `mlx-vlm` setup from `./bench helpers qwen3.5-4b --dry-run`. Then run `python3 scripts/drafters.py rows qwen3.5-4b --out pair.cells`, save `{"devices": ["this-mac"], "lists": {"this-mac": "pair.cells"}}` beside it as `FILE` and run `./bench cloud-week --settings FILE`. |
| `drafter-file=<name>` | with `drafter=` on Android `llama.cpp` rows: the helper model's GGUF in the same Hub repository, where it is a file of its own (`mtp-gemma-4-E2B-it.gguf`). It is sent to the phone for the `on` row only. On a Mac omit this option on both halves if the model's own GGUF holds the helper. For a separate helper, name it on both halves as `FILE.gguf` or `OWNER/NAME/FILE.gguf` for another repository. Both run in the pinned `llama-server` ([example](mac-llama-helper.cells)). On Mac `mlx-swift` and `mlx-vlm` rows: the helper model's own Hub repository (`mlx-community/Qwen3.5-4B-MTP-4bit`), named in both rows |
| `adapter=igpu` | `windows` `litert-lm` `backend=gpu` rows only: the GPU the row asks Windows for, when it is not the one the engine takes by itself (the discrete one). `igpu` = the integrated GPU, through Windows' per-app graphics preference (`GpuPreference=1;` on the tool's exe; `windows/run_job.ps1` sets it before each run and removes it after). Arm identity: the records carry `litert-lm-gpu-igpu`, each keeps the GPU its run's log selected (`conditions.gpuAdapter`), and a run whose log names another GPU, or that ran without its value, is not counted (`windows/README.md` "Two GPUs") |
| `threads=N` | How many CPU threads the engine runs with: Windows CPU rows of LiteRT-LM and llama.cpp (1–16) and Mac rows of ExecuTorch with `backend=xnnpack` (1–32). The record and its harness stamp name the count, and the row stays in the same column of the tables. A Windows CPU row of llama.cpp also takes `threads-prompt=N`, the count for the prompt alone. |
| `cpu-threads=N` | `windows` `litert-lm` `backend=cpu` rows: the tool gets `--num_cpu_threads=N`. Without it the engine takes its own count, 4. The records carry the arm `litert-lm-cpu-threads<N>`, and a run whose log states another count is flagged `cpu-threads-mismatch` |
| `engine-build=<release>-metal` | on `mac` `litert-lm` GPU rows: LiteRT-LM's library built from that release's source with the Metal backend, the arm `litert-lm-metal`; without it the released library, which runs on WebGPU (docs/dashboard-cells-v1.md "LiteRT-LM on the Mac's GPU"). On Android rows `engine-build=` names a build of `android/engine-pins.json` (android/README.md "Side builds") |
| `passes=4\|5` | Windows rows can set the passes per launch independently of `runs=` and the job default. The median of passes 2 through 4 counts in both cases. |
| `engine=package` | `windows` `litert-lm` `backend=cpu\|gpu` rows only: the row runs Google's own wheel for Windows (`litert-lm-api` on PyPI) instead of the program that `windows/build_litert_lm.ps1` builds. The arm stays the same; the record's `engineArtifact` names the wheel and its library, and the capture file ends in `__package`. A `native-benchmark` row needs `regime=warm`. Which wheel: `windows/engine-pins.json`, `litert-lm-package` (`windows/README.md` "Google's package") |
| `thinking=off\|model-default` | Mac `uzu` reasoning mode; part of capture identity, stamped in each record; default `model-default` |
| `recipe=<name>` | required for Mac `uzu`: converter/publisher recipe, e.g. `lalamo-d1cfe68e-bfloat16-default`, `lalamo-d1cfe68e-qwen3-4b-mlx-affine-4bit-gs64` or `Mirai-M`; bare bit counts are rejected. `file=` names an own-export directory under `UZU_MODEL_DIR`. Android `tts-rtf-*` rows: the graph set beside the talker — absent = the sample's default set, `mtp-folded-int8-codec-split` = the repo's fast graphs (`docs/tts-rtf-v1.md` "Fast-graph recipe row") |

`mlx-vlm` is a Python tool that others have built on MLX. Its rows need `revision=`, `drafter=` and `drafter-file=`. They run in the environment that `environment.lock.json` names (`arms.mlx-vlm.mac`) and stand only in “With and without a helper model”, under the tool's own name. Where a helper's page asks for a number of guesses, `models/drafters.json` holds it as `blockSize`.

## Conventions

- Order cells light → heavy; give >=3B models `cooldown=300` (SoC heat the 4-level
  thermal gate can't see).
- Anchor choice: a fast, stable cell of a runtime that is not the one under test.
- Interleave arms per model block (fairness rule 11): list the arms of one model
  together, not one arm's full ladder then the next.

## Files

- `apple-warm-matrix.cells` — the standing iPhone warm matrix (migrated from
  `scripts/cells_full_warm_matrix.txt`).
- `anchors.cells` — reference benchmarks for each set of runs, one (or two) per platform.
- `release-regression-litert.cells` — the cells re-measured when a LiteRT-LM
  release ships.
- `dashboard-text-v1.cells` — the dashboard's initial text-only model set
  (Gemma 4 E2B/E4B, Qwen3 0.6B/1.7B/4B) with LiteRT-LM and llama.cpp on Android, iOS and Mac, and MLX Swift on iOS and Mac, plus (v2, 2026-09-08) Core AI on iPhone and Mac —
  own side-loaded exports, the Gemma 4 rows `exclude=` with their reason —
  with Qwen3.5-0.8B and LFM3-1.7B on all three platforms and Qwen3.8-27B
  and Gemma 4 26B-A4B on Mac since 2026-12-19. See
  `docs/dashboard-cells-v1.md`. Re-measured on a schedule by the recurring
  job (`docs/dashboard-recurring-job-v1.md`, `./bench dashboard-job`).
- `asr-rtf-v1.cells` — the ASR real-time-factor cells (Moonshine tiny, Whisper
  tiny, Parakeet TDT 0.6B v3, Qwen3-ASR-0.6B × litert-lm cpu / gpu on the Mac, Android and the iPhone)
  plus the reference benchmark for the Mac runs; the task family, its audio set and the
  instrument (LiteRT-LM `main` `omni/asr` CLI) are defined in `docs/asr-rtf-v1.md`.
- `dashboard-text-v1-android-{t,qwen06,qwen17,e2b,qwen4b-short,qwen4b-long,b2}.cells` split the Android rows for storage
  or time limits. The job can rotate pushed copies between files.
- `dashboard-text-v1-ios-{t,b1,b2,a}.cells` and `dashboard-text-v1-mac-{t,u,b,a}.cells` split the iPhone 18 Pro and M4 Max
  sets into one session per file. On each platform, part t covers the 2026-12-19
  additions (the Mac's two large models: part u). Every split starts with the parent set's anchor and keeps the parent's rows in their order. It can leave an option of a row out.
- `iphone-beside-v1.cells` — the short list for an engine's new version beside the pinned one on the iPhone
  (scripts/iphone_beside.py takes the rows of the engine that differs; no `beside=` on ios rows).
- `vl-response-v1.cells` — the vision-language response-time cells (SmolVLM2-500M,
  LFM2.5-VL-450M / 1.6B int4 fixB, InternVL3-1B, Qwen2-VL-2B, Gemma 4 E2B ×
  litert-lm cpu / gpu on the Mac and Android): one pinned CC0 image + one prompt through
  LiteRT-LM's own CLI; `docs/vl-response-v1.md`.
- `dashboard-executorch-v1-{android,mac}.cells` — the ExecuTorch arm (own exports of the
  dashboard model set with ExecuTorch v1.5.1, XNNPACK; short-chat and the 1K text task):
  `docs/executorch-arm-v1.md`.
- `dashboard-native-v1-mac.cells` runs the forced 1,024 / 256 task in weekly part `n`.
- `dashboard-coreai-v1-mac.cells` runs five 2,048-token Core AI exports and LiteRT-LM NPU for Gemma 4 E2B in part `c`.
  The iPhone stock list runs by hand. See `docs/coreai-arm-v1.md`.
- `tts-rtf-v1.cells` — the TTS real-time-factor cells (Qwen3-TTS-12Hz-0.6B-Base
  through its public LiteRT reference pipeline on the Mac CPU and, since 2026-09-27,
  the sample's own Android app on the Galaxy S26 CPU, ASR round trip as the audio
  check; since 2026-09-29 a second android row for the repo's fast graphs, run
  interleaved with the default row); `docs/tts-rtf-v1.md`.
- `dashboard-ortgenai-v1.cells` — the ONNX Runtime GenAI arm (2026-10-07): Qwen3
  0.6B / 1.7B / 4B on the onnx-community GenAI folders, short-chat and the 1K text
  task at context-tokens=2048, Mac CPU and WebGPU, Android and iPhone CPU, Gemma 4 E2B / E4B `exclude=` with their reason;
  `docs/ortgenai-arm-v1.md`.
- `ynnpack-onoff-v1-<phone>-<list>-android.cells` compares the two LiteRT-LM CPU settings
  and GPU on each file. `scripts/ynnpack_round.py` supplies the phone's start limit and rest.

## Validation

```
python3 scripts/validate_cells.py matrices/*.cells            # grammar + semantics
python3 scripts/validate_cells.py --require-anchor FILE       # regression matrices
python3 scripts/validate_cells.py --catalog catalog.json FILE # preflight model ids
```

`catalog.json` comes from `yardstick list --json` (the Mac CLI compiles the same
`ModelCatalog.swift` the iOS app ships, so it validates iPhone cells too).
CI runs the plain form on pull requests and pushes to `main` (`cells-valid` job).
