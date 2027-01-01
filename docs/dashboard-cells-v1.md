# Dashboard cells v1 — the text-only model set (prepared 2026-09-05)

This page is for the people who run this repository's nightly measurements. To measure your own device, start at the
[README](../README.md).

The first cell set of the comparison dashboard (2026-09-07):
five text-only models, across the
three engines that publish an artifact for every one of them, on Android,
iPhone and Mac. One command per platform re-measures it. This page is the
cell table, the bundle inventory (what exists, what is missing), the
status of the other arms including a first look at Mirai, and the open
questions.

Cells file: `matrices/dashboard-text-v1.cells` (v1: 45 cells, 5 models × 3
arms × 3 platforms; v2 since 2026-09-08 adds the Core AI arm on iPhone and
Mac — 10 rows, of which the 4 Gemma 4 rows are `exclude=` with their reason —
see "Core AI arm (v2)" below; validated by `scripts/validate_cells.py`).

```bash
./bench matrix matrices/dashboard-text-v1.cells --platform android   # Galaxy S26 or Pixel 8a (BENCH_ANDROID_SERIAL)
./bench matrix matrices/dashboard-text-v1.cells --platform iphone    # iPhone 17 Pro (BENCH_UDID)
./bench matrix matrices/dashboard-text-v1.cells --platform mac       # Mac M4 Max
```

## Weekly additions (2026-12-19)

Part `t` runs first in each split (the Mac's two large models are part `u`). Each model has `short-chat` and `long-context-1024-gen256` rows.
The long task sets `context-tokens=2048` on LiteRT-LM and llama.cpp. Android GPU rows use
`v0.21.0-pregpu`. Mac and iPhone use the default LiteRT-LM GPU backend.

| Model | LiteRT-LM | llama.cpp | MLX |
|---|---|---|---|
| Qwen3.5-0.8B | `litert-community/Qwen3.5-0.8B` GPU `Qwen3.5-0.8B_mixed48_h1024.litertlm`, Android CPU the same file | `bartowski/Qwen_Qwen3.5-0.8B-GGUF` · `Qwen_Qwen3.5-0.8B-Q4_K_M.gguf` | `mlx-community/Qwen3.5-0.8B-MLX-4bit` |
| LFM3-1.7B | `litert-community/LFM3-1.7B-LiteRT` GPU `LFM3-1.7B_mixed_int4_gpu_ekv2048.litertlm`, on the Mac and the Galaxy S26 `LFM3-1.7B_int4_gpu_ekv2048.litertlm`, Android CPU `LFM3-1.7B_mixed_int4_ekv2048.litertlm` | `LiquidAI/LFM3-1.7B-GGUF` · `LFM3-1.7B-Q4_K_M.gguf`, on the CPU of the Galaxy S26 `bartowski/LFM3-1.7B-GGUF` · `LFM3-1.7B-Q4_0.gguf` | `LiquidAI/LFM3-1.7B-MLX-4bit` |
| Qwen3.8-27B | `litert-community/Qwen3.8-27B/wi4b32_32k` | `unsloth/Qwen3.8-27B-GGUF` · `Qwen3.8-27B-UD-Q4_K_M.gguf` | `mlx-community/Qwen3.8-27B-4bit` |
| Gemma 4 26B-A4B | `litert-community/gemma-4-26B-A4B-it-litert-lm` · `gemma-4-26B-A4B-it-gpu.litertlm` | `mlboydaisuke/edge-llm-bench-files` · `gemma-4-26B-A4B-it/gemma-4-26B-A4B-it-Q4_0-pure.gguf` | `mlx-community/gemma-4-26b-a4b-it-4bit` |

The last two models have Mac rows only, with a 60 s cooldown. Their LiteRT-LM files
contain 15,169,077,248 and 16,655,429,236 bytes respectively. Each exceeds
the iPhone 18 Pro RAM (11,555 MB) and the MemTotal of the Galaxy S26 (11,389,756 kB). Reserve space for the OS and runtime as well.

## Original model set

| Model | In v1 | Note |
|---|---|---|
| Gemma 4 E2B | yes | measured before on LiteRT (all platforms); MLX and llama.cpp rows are new |
| Gemma 4 E4B | yes | new on every arm |
| Qwen3 0.6B | yes | the anchor model; measured on every arm that had rows |
| Qwen3 1.7B | yes | litert-community has shipped an INT8 `.litertlm` since 2026-06-25 and the dynamic INT4 wi4b32 GPU build since 2026-08-05; the catalog carried only our own conversion until today's entry |
| Qwen3 4B | yes | LiteRT measured on iPhone (2026-08-19, thermally noisy); everything else new |
| Qwen3.5 | placeholder, disabled | not in v1; litert-community repos refreshed 2026-09-04 (0.8B/2B int8, 4B int8 + mixed_int4) |
| LFM2.5 | placeholder, disabled | not in v1; litert-community LFM2.5-1.2B-Instruct ships int4 / int4_gpu / int8 |

Task: `short-chat`, the cross-arm standard cell (same prompt and token budget
on every arm). The 1024-prefill / 256-decode / ctx-2048 column
(`long-context-1024-gen256`, methodology
`protocol-gemma4.md`) is the natural second task and was not in v1 —
open question 3 below; the Mac leg of a deeper column (p≈2K / g=256, three
KV allocations) was measured 2026-09-18, section "Long-context column".
Since 2026-10-06 the weekly set carries it: section "Second task in the
weekly set".

## Cell table

Recipes differ per arm by design and travel in every row
(`quant-per-arm-rule`, `quant-label-rule`): LiteRT Gemma 4 is Google's wNa8o8
mobile schema (a co-designed weights+runtime package, non-transferable);
LiteRT Qwen3 0.6B/4B are TorchAO mixed INT4; LiteRT Qwen3 1.7B is dynamic
INT4 block-32 (the GPU-graph build) with the INT8 file on CPU; MLX is 4-bit
(Gemma 4: the QAT OptiQ builds, the catalog's cross-runtime build); llama.cpp
is unsloth Q4_K_M (PTQ — Google's own QAT GGUF is unloadable as shipped,
verified 2026-07-18, catalog comment).

### Android — Galaxy S26 / Pixel 8a (two LiteRT cells per model: cpu, gpu; llama.cpp = official CPU-only binary)

| Model | LiteRT-LM file (cpu / gpu) | llama.cpp GGUF |
|---|---|---|
| Qwen3 0.6B | `Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm` (both; `qwen3_0_6b_mixed_int4.litertlm` until 2026-10-19, section "Qwen3 0.6B LiteRT-LM file (2026-10-19)") | `Qwen3-0.6B-Q4_K_M.gguf` (session anchor), on the CPU of the Galaxy S26 `Qwen3-0.6B-Q4_0.gguf` |
| Qwen3 1.7B | `Qwen3_1.7B.litertlm` (INT8) / `Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm` | `Qwen3-1.7B-Q4_K_M.gguf`, on the CPU of the Galaxy S26 `Qwen3-1.7B-Q4_0-pure.gguf` |
| Gemma 4 E2B | `gemma-4-E2B-it.litertlm` (both) | `gemma-4-E2B-it-Q4_K_M.gguf` |
| Qwen3 4B | `qwen3_4b_mixed_int4.litertlm` (both) | `Qwen3-4B-Q4_K_M.gguf`, on the CPU of the Galaxy S26 `Qwen3-4B-Q4_0-pure.gguf` |
| Gemma 4 E4B | `gemma-4-E4B-it.litertlm` (both) | `gemma-4-E4B-it-Q4_K_M.gguf` |

The Q4_0 files come from `ggml-org/Qwen3-0.6B-GGUF` and `mlboydaisuke/edge-llm-bench-files`. They were the faster ones when both files of a model ran there in turns. The other phones keep the Q4_K_M files.

### iPhone and Mac M4 Max (LiteRT, llama.cpp and MLX on Metal, Core AI on the GPU since v2)

Thought-channel note (2026-09-10): `.litertlm` bundles whose header declares a `thought`
channel (litert-community's `Qwen3-1.7B_dynamic_wi4b32_afp32`, the 0.6B wi4b32 file, every
litert-torch-main export) stream their thinking on that channel. Until 2026-09-10 the Apple
LiteRT adapter capped only the visible answer, so those rows decoded several hundred hidden
tokens against the 128-token budget (the 2026-09-08 Mac row of Qwen3-1.7B: 579 tokens,
TTFT 2.2 s) and a capped run's rate was computed over a window that held them. The adapter
now counts channel text like plain content, so every arm is capped at the same total budget
and TTFT means the first generated token on every arm; rows captured before that date under
this id keep their recorded values and are read with this note.

| Model | LiteRT-LM | MLX | llama.cpp | Core AI (v2, own export) |
|---|---|---|---|---|
| Qwen3 0.6B | `litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32` (`litert-community/Qwen3-0.6B` until 2026-10-19 and for the LiteRT-LM anchor, section "Qwen3 0.6B LiteRT-LM file (2026-10-19)") | iPhone `Qwen/Qwen3-0.6B-MLX-4bit`, Mac and both anchors `mlx-community/Qwen3-0.6B-4bit` | `ggml-org/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_0` | `core-ai/qwen3-0.6b-4bit-gpu` — INT4 dynamic, macOS-27-era export (the 26-era one decodes garbage; below) |
| Qwen3 1.7B | `litert-community/Qwen3-1.7B` (new catalog entry) | iPhone `Qwen/Qwen3-1.7B-MLX-4bit`, Mac `mlx-community/Qwen3-1.7B-4bit` | `mlboydaisuke/edge-llm-bench-files/Qwen3-1.7B/Qwen3-1.7B-Q4_0-pure.gguf` | `core-ai/qwen3-1.7b-gpu` — INT4 dynamic |
| Gemma 4 E2B | `litert-community/gemma-4-E2B-it-litert-lm`, on the GPU of the Mac `litert-community/gemma-4-E2B-it-litert-lm/gemma-4-E2B-it-gpu` | `mlx-community/gemma-4-e2b-it-qat-OptiQ-4bit` | `unsloth/gemma-4-E2B-it-qat-GGUF/gemma-4-E2B-it-qat-UD-Q4_K_XL` | `core-ai/gemma4-e2b-gpu` — `exclude=ple-bundle-needs-engine-patch` |
| Qwen3 4B | `litert-community/Qwen3-4B` | iPhone `Qwen/Qwen3-4B-MLX-4bit`, Mac `mlx-community/Qwen3-4B-4bit` | `mlboydaisuke/edge-llm-bench-files/Qwen3-4B/Qwen3-4B-Q4_0-pure.gguf` | `core-ai/qwen3-4b-gpu` — INT4 dynamic |
| Gemma 4 E4B | `litert-community/gemma-4-E4B-it-litert-lm`, on the GPU of the Mac `litert-community/gemma-4-E4B-it-litert-lm/gemma-4-E4B-it-gpu` | `mlx-community/gemma-4-e4b-it-qat-OptiQ-4bit` | `unsloth/gemma-4-E4B-it-qat-GGUF/gemma-4-E4B-it-qat-UD-Q4_K_XL` | `core-ai/gemma4-e4b-gpu` — `exclude=ple-bundle-needs-engine-patch` |

Until 2026-12-27 llama.cpp ran unsloth's Q4_K_M files here, and LiteRT-LM on the Mac the first files of Gemma 4. Their rows stay in the lists as `exclude=` rows and keep their last number.
On the Mac the text lists still run both files of Qwen3 in turns.

For MLX on the iPhone, Qwen's files share one scale across 128 weights. The mlx-community files share one across 64.
The [iPhone 18 Pro trial](../results/trials/2026-12-28-mlx-groups-of-128-iphone18pro-gpu) compared the two for each model.
The old iPhone rows keep their last numbers. The 0.6B anchor still runs the mlx-community file.

The first run of a cell is its gate: one that fails stays in the table as an `exclude=` row with the reason
(`failed-runs-stay`). What is measured by now: [`results/summary/README.md`](../results/summary/README.md#which-runtime-is-measured-on-which-device).

## Bundle inventory (checked live on Hugging Face, 2026-09-05)

Every cell has a published artifact. Nothing needs converting. The one gap
the catalog used to carry — "litert-community has no Qwen3 1.7B" — was a
stale comment, not a missing artifact: the repo has existed since 2026-06-25
(INT8) and gained the wi4b32 GPU build on 2026-08-05; today's entry closes it.

| Arm | Artifact | Size | On the bench host now |
|---|---|---|---|
| LiteRT-LM | `gemma-4-E2B-it.litertlm` | 2.59 GB | yes — sha256 identical to HF; the repo head moved on 08-07 and 08-31 (added `-gpu` and Tensor G6 variants) but this file is unchanged since the pinned 07-10 revision |
| LiteRT-LM | `gemma-4-E4B-it.litertlm` | 3.66 GB | no |
| LiteRT-LM | `qwen3_0_6b_mixed_int4.litertlm` | 0.50 GB | no (evicted by a cache clean-up; measured before) |
| LiteRT-LM | `Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm` / `Qwen3_1.7B.litertlm` | 0.98 / 2.06 GB | no |
| LiteRT-LM | `qwen3_4b_mixed_int4.litertlm` | 2.66 GB | no |
| llama.cpp | `Qwen3-0.6B-Q4_K_M.gguf` | 0.40 GB | yes |
| llama.cpp | Qwen3 1.7B / 4B, Gemma 4 E2B / E4B `Q4_K_M.gguf` | 1.11 / 2.50 / 3.11 / 4.98 GB | no |
| MLX | Qwen3 0.6B / 1.7B / 4B `-4bit` | 0.34 / 0.97 / 2.26 GB | no (Apple runners download on first use) |
| MLX | Gemma 4 E2B / E4B `-qat-OptiQ-4bit` | 4.27 / 6.52 GB text weights (+0.95 GB vision file each) | no |

The host cache feeds the Android pushes (about 22 GB to fetch for both
Android arms); the Apple runners download into their own caches on first
use (about 14 GB of MLX weights plus the LiteRT and GGUF files again). Disk
free on the host today: 276 GB.

Harness changes that came with this set (same commit): the three catalog
entries above, a display name for Qwen3 4B, and the cells file. The catalog
preflight against the currently built yardstick (built 2026-09-01) flags
exactly the three new ids — expected until the Apple binaries are rebuilt.

## Before the first run

1. Rebuild the Apple binaries so the catalog entries exist: `bootstrap.sh`
   then `scripts/build_yardstick_mac.sh` for the Mac, the iOS app through
   Xcode (signing and the increased-memory entitlements are GUI steps).
2. Pre-fetch the Android artifacts into the host cache; a multi-GB download
   inside a thermal session is wasted cooldown.
3. Keep the phones attached and, on the iPhone, Auto-Lock off: a locked
   phone refuses the headless launch (it cost the E4B LiteRT cell on
   2026-09-05). Set `BENCH_UDID` (`./bench doctor` warns that 7 devices are
   visible). Check the devices' hold files before starting.
4. Check storage separately from working memory. The original set
   needed about 28 GB on an Android device (models plus LiteRT's XNNPACK
   caches) and about 35 GB of app storage on the iPhone (staged files plus
   in-app MLX downloads). Use the split Android lists when space is tight.
5. Budget about half a day per platform including downloads; cooldowns
   dominate (300 s before every Gemma 4 and 4B cell).

## First pass (2026-09-05)

The first pass covered the Galaxy S26, the Mac M4 Max and 14 of 15 cells on the iPhone 17 Pro. S26 (campaign
`results/raw/2026-09-05-dashboard-v1-android/`): 15 cells × 3 runs, every
run at thermal nominal, no gate flags, no failures — including the
first-ever rows for Gemma 4 E4B and Qwen3 1.7B on any arm, and the first
Gemma 4 CPU rows. The 4B-class cells fit: Qwen3 4B and Gemma 4 E4B hold
5.4–5.9 GB resident on the CPU arms of this 12 GB phone.

The Mac M4 Max pass followed the same morning (campaign
`results/raw/2026-09-05-dashboard-v1-mac/`): 15 cells × 4 runs (anchor 3),
every run at thermal nominal, all 15 first-time Mac cells ran including the
6.5 GB OptiQ E4B build. One gate retry: the llama.cpp Qwen3 0.6B capture
spread 12% on its first attempt, was quarantined as `.jsonl.attempt1`, and
the retry stands. Prefill figures from the short-chat prompt (about 21
tokens) are dominated by fixed overhead and are not the card-comparable
prefill number — that is the 1024-token task (open question 3).

iPhone 17 Pro, same afternoon (campaign `results/raw/2026-09-05-dashboard-v1-ios/`):
12 of the 15 cells, 4 runs each (anchor 3), plus two of the three E4B cells in an
evening fill-in (below). The phone sat at thermal "fair"
while charging, the state this device reports when plugged in a warm room
(devices/iphone-17-pro.md); the MLX anchor read 179 tok/s, the same value
as the newest all-nominal anchor (2026-09-04), so the session is admissible
under that device's rule, and every capture carries its `HOT` gate note
(quarantined first capture in `device-jsonl-flagged/`, retry kept). The
three Gemma 4 E4B cells did not produce rows: the LiteRT launch was refused
because the phone was locked at that moment, the MLX cell failed with "No
space left on device" while fetching the 7.5 GB OptiQ E4B repo (the phone's
storage was full after the day's staging and downloads), and the llama.cpp
cell's app process died during model load with the storage still full — not
established as a memory ceiling. A fill-in attempt for the E4B cells at
14:50 lost the device connection before its anchor ran (aborted, noted in
`2026-09-05-dashboard-v1-ios-e4b/`). A second fill-in in the evening
(`2026-09-05-dashboard-v1-ios-e4b2/`, own anchor at nominal, 177–179 tok/s)
captured the LiteRT and llama.cpp E4B cells — both gate-retried, the LiteRT
capture spreading 34% on its first attempt and its retry crossing into fair —
while the MLX E4B cell failed again with "No space left on device" after
fetching 40% of the 7.5 GB repo. On 2026-09-06, with storage freed, a fourth
fill-in (`2026-09-06-dashboard-v1-ios-e4b4/`, anchor nominal) completed the
fetch and then lost the app to a SIGKILL during model load: the 6.5 GB of
OptiQ E4B text weights do not fit the app's memory on this phone. That row now
carries `exclude=app-killed-at-model-load-sigkill` in the cells file; the
smaller `mlx-community/gemma-4-e4b-it-4bit` build (5.1 GB) is the candidate
for an iPhone MLX E4B row (open question 6). The LiteRT E4B retake in the same
session ran hot again (both captures HOT, retry kept at 14–15 tok/s in fair),
so the phone's E4B LiteRT figure is a fair-state number until a cooler sitting.

For Android LiteRT-LM, a missing cache marker can flag a launch as `firstEver`.
The summary also checks the engine’s cache report and, on the CPU, the stored log.
It keeps all passes of a cache build and marks them `first_ever=True`.
The usual speed calculation skips those passes. See [GPU memory and VmRSS](../methodology/android.md#gpu-memory-and-vmrss).
The Android llama.cpp rows run at `n_ctx` 4096, their
standing setting, while the LiteRT rows run at each bundle's default context
— both recorded per run (`conditions.contextTokens`); decode on a
150-token conversation is not expected to move with it, the resident memory
column does (an inference, not measured here). The litert-community card's
own S26 figure for the Qwen3 1.7B GPU file (40.5 tok/s, 205-token prompt,
`litert_lm_advanced_main`) sits above this cell's 33.7 — a different
protocol; a card-comparable number is the 1024-token task's to produce.
Every S26 cell that had an earlier row (the anchor and the three Qwen3 0.6B
cells) reproduces its 2026-08-25 value within a few percent, so the session
is not a drift outlier.

Mac reading note: every llama.cpp cell on the Mac completes its four runs
and writes its records, then the yardstick process aborts at exit inside
llama.cpp b8999's Metal teardown (`ggml_metal_rsets_free` → `ggml_abort`,
crash reports of 2026-09-05). The runner records that exit code as `FAIL`
in `FAILURES.txt`; the rows stand (`failed-runs-stay`) and the gate verdicts
are unaffected. It is a harness/engine exit-path defect to chase, not a
measurement.

Per-cell medians are in `results/summary/device-runs.csv` (campaigns
`2026-09-05-dashboard-v1-android` and `-mac`); cross-runtime standings
render locally (`LEADERBOARD.md`) and are not published in this repo by
design.

## Status of each arm

On which devices an arm is measured, and with how many models, stands in [`results/summary/README.md`](../results/summary/README.md#which-runtime-is-measured-on-which-device).
The release each arm runs is in `android/engine-pins.json` (`android_pins`) for the phones with Android and in `environment.lock.json` for the
Mac and the iPhones.

| Arm | Platforms | In v1 | Status |
|---|---|---|---|
| LiteRT-LM | Android, iPhone, Mac | yes | Android binary built from source at the tag — the releases have shipped no arm64 Android binary since v0.11.0 (2026-05-07) |
| MLX (`mlx-swift-lm`) | iPhone, Mac | yes | with `mlx-swift-lm` 60bd0d7 Gemma 4 loaded only at the 2026-07-06 re-upload revision of the mlx-community repos, which is HF main today |
| llama.cpp | Android, iPhone, Mac | yes | Android: official CPU-only binary; the NPU (Hexagon) and Adreno GPU (OpenCL) rows run the release's official Snapdragon asset as a side build — section "NPU and Android GPU rows" below |
| Core AI (Apple) | iPhone, Mac | v2 (2026-09-08) | own exports, side-loaded; Qwen3 0.6B/1.7B/4B rows active, the Gemma 4 rows `exclude=` because their per-layer-embedding bundles need the unpublished engine patch — "Core AI arm (v2)" below |
| Core AI stock (`core-ai-ane`) | iPhone, Mac | separate cells (v3, 2026-10-08) | Apple's exports on the Neural Engine, all five models — "Core AI arm (v3)" below |
| Mirai (uzu) | Mac | separate cells | wired on Mac 2026-09-24, smoke only; [docs/uzu-arm-v1.md](uzu-arm-v1.md) |
| ONNX Runtime GenAI | Mac (CPU, WebGPU), Android (CPU), iPhone (CPU) | separate cells | since 2026-10-07; "ONNX Runtime GenAI arm (v1, 2026-10-07)" below |

### A newer release beside the pinned row (`beside=`, 2026-12-19)

Another runtime's rows stay on the release they are compared at; a newer release is added beside them, not in their
place. A cells line with `beside=<tag>` (a release tag such as `v1.6.0` or `b13368`, or `b13368-snapdragon` for llama.cpp's
build for the GPU, as its records name it) is its own slot, `<arm> <tag>`,
and takes only the records stamped `engineVersion` = `<tag>`; the standing cell of the same platform, arm and model
leaves those records out. Without such a line nothing changes: a cell that holds several release tags still shows the
newest one (`render_leaderboard.latest_session`). When the pinned release itself moves, the beside line goes with it.
Both surfaces read the same lines: `scripts/render_dashboard.py` and `scripts/render_leaderboard.py`.

On an Android phone both releases of llama.cpp lie side by side, and llama.cpp takes its CPU part from the tool's folder or
the one it was started in. Each launch says which file that was (`conditions.engineParts`); the number of a run
on another folder's part, or of a beside run that does not say it, stands with that reason beside it, in no order and in no
comparison of versions (`scripts/run_flags.py` `told_words`), and a release without a CPU part for the phone is flagged
`no-cpu-part-for-this-phone`.

llama.cpp's GPU lines stand in lists that are full, so they take none by themselves. A phone in `ops/dashboard-v1/schedule.json`
names the models whose GPU lines do: `"gpu_lines": ["unsloth/Qwen3-1.7B-GGUF"]`, in each of its lists that has such a line.

The beside line is measured in the same capture session as the pinned line, so the two rows never pool across sessions. On the
Mac, `scripts/bench_matrix_mac.sh` runs an ExecuTorch beside line with that release's runners
(`BENCH_EXECUTORCH_TAG=<tag>`: `.build/executorch-<tag>[-<backend>]/`) into its own capture file (`…_beside<tag>`),
and the runner refuses to start (exit 75, SKIPPED, nothing runs) unless that build's sha256 is the one
`ops/beside-pins.json` registers for `<tag>`, so a beside record never stamps the pin or `unknown` and never lands
in the pinned row (`ET_MAC_RUNNER_DIR`, which names the pinned runners, is ignored for a beside line). The
weekly job starts each capture session in a fresh campaign folder, so a beside line added later never resumes an older
capture. The Mac's mlx-lm lines do the same with a Python environment, and its LiteRT-LM, llama.cpp and MLX Swift lines
with a second program (the sections on MLX in two versions and on two Mac programs, below). A beside line of another runtime is dropped before the session starts
(`beside-not-supported`, in SKIPPED.txt) until its runner learns the same.
On Windows (LiteRT-LM and llama.cpp), `<tag>` is a release `windows/engine-pins.json` registers. The two lines' runs take
turns, run 1 of the pinned line, run 1 of the beside line, run 2 of the pinned line and so on, each release from an engine
dir of its own; a tag the file does not hold leaves that line out with the reason, and the pinned line runs as always.

### A row whose context changes (`context-was=`, 2026-12-23)

`context-tokens=2048 context-was=672` on a row of a table's file: the row ran with 672 before and runs with 2,048 from now on.
Until an admitted session has a number of it with 2,048, the row is the older one: its last number, under a context of 672. With
the first new number it is the 2,048 row, and stays it: a later run that the text check or the cap rule leaves without a number
is shown as that. The row is never empty in between, and a number never stands under a context it was not measured with.

Each device changes over by itself. A phone that is not measured again keeps its number under 672, while the row of the measured
phone stands under 2,048; every device has a grid of its own, so all numbers of one grid row have one context. A series
(`scripts/regression_watch.py`) changes over with its device's row, so a speed with one context is not compared with a speed with
the other.

A line with `beside=` runs with the pinned row's current `context-tokens=`. The pinned row alone carries `context-was=`.

Every reader of a table's file gets the row's context from `load_cells` (`scripts/render_dashboard.py`): `context_tokens`, and
under `context_on` the devices where the row still stands for the older one. The files that a device runs name the new context
alone. Without the option, a device that was not measured with the new context has an empty row.

On the phones a newer release that hangs, crashes or is not there never costs the pinned rows a launch: its rows are left out
(`CELL_LEFT_OUT` in SKIPPED.txt), for the run, the night or for good
([dashboard-recurring-job-v1.md](dashboard-recurring-job-v1.md) §18).

### A list that is only for the spread by chance (2026-12-24)

How far two runs of one version lie apart by chance is measured by running that version beside itself. Such a list says so in a
line of its own, with the reason in its own words:

```
# only for the spread: one version beside itself
```

Its records are published like all others, and no table takes a number from them: not the summary, the leaderboard, the dashboard, a
chart or the page. The mark goes with the run, not with the name of the list or with who started it: the runner writes the words
beside the records before the first one (`results/raw/<campaign>/SPREAD_ONLY.txt`, `scripts/list_copy.py`), and
`scripts/build_summary.py` leaves such a folder out as it leaves out a comparison's (`compare.json`). When the job ran the list and its
anchor was good, `SESSION.json` says `"admitted": false` with these words as the reason and again under `spread_only`; the list has run
for this week all the same. With a bad anchor it is a refused run like any other. A row of it without a number, or one that the check
holds back, waits for the list's next turn: in a list of its own, without the mark, it would be in the tables. Only
`scripts/count_moves.py` reads these records.

### Mac rows in turns

A `turns=` group runs twice in opposite orders. Keep its rows together and its anchor outside the group.
With multiple explicit rounds, the round order applies to the whole list. LiteRT-LM prepares each weight
cache with one unrecorded pass before the cooldown and keeps it through the reverse launch. The runner
drops closed caches after the group. A cache still open at exit keeps its cleanup note for the next run.

On the Mac and attached iPhones, give adjacent LiteRT-LM rows the same `turns=` label and set
`sampler=file` (the model's sampler) then `sampler=top1` (the most likely token) to run file, top1, top1, file.

### LiteRT-LM on the Mac GPU with Python

Use Python 3.14.6 on Apple silicon. Check the wheel's SHA-256 against
`arms.litert-lm-python.mac` in `environment.lock.json`. From the folder with the wheel and its dependencies, run

```sh
python3.14 -m venv ~/venvs/litertlm0210
~/venvs/litertlm0210/bin/python -m pip install --no-index --find-links . ./litert_lm_api-0.21.0-py3-none-macosx_12_0_arm64.whl
```

Put the named file in the Hugging Face cache at the given commit. The runner checks the interpreter,
package, library and local file before loading the model. It downloads nothing.

```
mac litert-lm-python litert-community/gemma-4-E2B-it-litert-lm long-context-1024-gen256 runs=3 file=gemma-4-E2B-it-gpu.litertlm revision=c6a1202a829ddd234650c1adaebfa7215c935c8b
```

Like `litert-lm run`, this row uses ring buffers for local attention when the file has an Artisan
text decoder that allows the GPU. The Swift package in `litert-lm` has no such switch in v0.21.0.
Python skips the disk cache for weights.

Both rows count the first pass in `runs` and reuse one engine. Text runs use the file's chat template.
Python takes the likeliest token. Swift normally uses the file's sampler. For files with a helper,
pair `drafter=off` with `drafter=on` or `drafter=adaptive` on a text task.
Fixed lengths such as `native-benchmark-1024x256` use the package's `Benchmark` and its own sampler.
The default context for them is 2,048 tokens, or both lengths together if that is more.

### MLX in two versions in one session (mlx-lm, 2026-12-23)

The `mlx-lm` arm runs Python MLX (mlx, mlx-metal, mlx-lm) on the Mac GPU through `scripts/mlxlm_mac.py`, so a newer
MLX core release is measured beside the pinned one in the same session. The pinned release is
`environment.lock.json` `arms.mlx-lm.mac` (MLX 0.32.5 with mlx-lm 0.32.2, venv `~/venvs/mlx0325`); a newer one is
an `mlx-lm` entry of `ops/beside-pins.json` (0.33.0, venv `~/venvs/mlx0330`, the same mlx-lm 0.32.2, so the two rows
differ in the core alone). Each entry names its venv, its package versions and the sha256 of the engine libraries
(`mlx/core`, `libmlx.dylib`, `mlx.metallib`, the PyPI macOS 27 wheels); the venvs' package sets are
`tools/python-envs/mlx0325.requirements.txt` and `mlx0330.requirements.txt`. This arm is not the Swift arm
(`mlx-swift`): mlx-swift 0.33.0 carries MLX core 0.32.4 (commit 36969c094); 0.33.1 carries 0.32.5.

```
mac mlx-lm mlx-community/gemma-4-e2b-it-4bit long-context-1024-gen256 revision=<40-hex> runs=3
mac mlx-lm mlx-community/gemma-4-e2b-it-4bit long-context-1024-gen256 revision=<40-hex> runs=3 beside=0.33.0
```

- A row names its folder: `revision=<40-hex>` (the Hugging Face cache snapshot) or `file=<absolute or ~ path>`;
  both are capture identity. Nothing is downloaded in a sitting (`HF_HUB_OFFLINE=1`); a folder that is not staged is
  SKIPPED before the cooldown.
- A row without `beside=` runs the pin; `beside=<version>` runs that registered release (`validate_cells.py` refuses
  an unregistered one and the pin itself). The runner takes the interpreter from the entry's venv
  (`MLXLM_PYTHON`, or `MLXLM_PYTHON_<version with underscores>` for a beside release, names another), and the
  instrument refuses (exit 75, SKIPPED, nothing runs) unless that interpreter's mlx, mlx-metal and mlx-lm versions
  and every engine library's sha256 are the entry's.
- Every record stamps `runtime` `mlx-lm`, `engineVersion` = the entry's MLX core release, and the package versions,
  library hashes, interpreter and slot (`pinned` / `beside`) in `conditions`; the capture file of a beside line ends
  in `_beside<version>` before the folder hash, so the page and the session check keep the two rows apart.
- The measurement is mlx-lm's own benchmark loop: one load, one generation the loop calls its warm-up, then `runs=` more
  in the same process. The first is a whole pass of the task and has a record too (cold, `passState` `first pass`), so
  that a launch shows where it begins. Only later passes count. Each uses greedy decoding for the full reply budget
  with stop tokens disabled and a prefill step of 2,048. The chat template wraps the text as one user turn.
- Use `short-chat` or any `long-context-<length>-gen256` in `prompts/text/budgets.tsv`. The `-noref` variant is excluded.
  The length is nominal. Each engine counts the tokens after applying its own template. Swift can stop early.
  For two counted passes use `runs=2` here and `runs=3` with Swift, which includes the first pass in its count.
- The runner applies `CELL_TIMEOUT` to each launch and honors the row's `cooldown=`. The weekly planner allows
  extra time and memory for longer texts. The capture gains a launch in one step. A stop leaves earlier rounds
  in place. If generation raises an error, the passes so far and the failed record stay together.
- In `mlx-lm-mac-v2-first-text`, and in `mlx-lm-mac-v1-2026-12-25` (one set of 2K texts), the first-token clock includes the
  chat template and tokenizer and stops at the first nonempty text. The wall-clock reply rate counts the tokens after that text through the last token.
- Alternate the two versions within the sitting: list the pinned and the beside line of each model next to each
  other and run the file with `ROUNDS=2` (the second round runs the list backwards, so each version is measured first
  once).
- Python MLX rows with a fixed length (`native-benchmark-1024x256`) come from `scripts/mlx_forced.py`. It reads the same
  token ids as the Swift arm, loads once and writes one record a pass. `--check` looks at the environment and the folder
  and loads nothing:
  `<venv>/bin/python scripts/mlx_forced.py --bench . --model-id mlx-community/Qwen3-0.6B-4bit --revision <40-hex> --spec 1024x256 --runs 4 --output <folder>/<file>.jsonl --check`

### Two Mac programs in one session (LiteRT-LM, llama.cpp, MLX Swift, 2026-12-23)

The Mac's `yardstick` holds one version of each runtime, so a newer release needs a second program, in `.build/beside/`.

For the release road use `python3 scripts/build_mac_beside.py VERSION --record` on the measuring Mac in place of
`--register` in the two commands below. It writes the entry and the facts of both programs to the folder named by
`release_programs` in `ops/local-paths.json`. The road checks the record and adds the entry with the lines when
`beside_auto` names `mac` or is `true`. For a page of your own, keep captures named `..._beside<tag>` out of the
pinned release's cells and history.

- **LiteRT-LM** comes as its project's release binary, so the second program is a published one:
  `./bench setup mac --beside <tag>` takes the archive that holds the release from `releases/index.json`, checks it and
  starts it once. A session fetches a missing one itself before its first line; after the same failure twice it stops
  trying and says which command a person runs.
- **llama.cpp** comes as its project's release binary too, but a Mac program with a newer one is rarely published. So the
  Mac that measures builds it, as for MLX below: `python3 scripts/build_mac_beside.py <tag> --register`. Both programs then
  hold the framework of the project's own release (`llama-<tag>-xcframework.zip`, checked against the digest GitHub gives
  for it, and again in the finished program). Its entry in `ops/beside-pins.json` stands under `llama.cpp-mac`. Where the
  pinned program is a published one, the second one is too. A new framework beside the old program would not do: the program
  is compiled against the framework's header, a structure that it passes by value changes every few releases, and the two
  would then give a wrong number, not an error.
- **MLX Swift** is compiled into the program together with the benchmark's own code, so the second program is built on the
  Mac that measures: `python3 scripts/build_mac_beside.py <version> --register` takes the commit the pinned program was
  built from, moves MLX and nothing else, and builds it with the same script (`scripts/build_yardstick_mac.sh`). No pin
  of the checkout moves. `--register` writes the program's entry into `ops/beside-pins.json`: the command, the commit and the
  SHA-256 of both programs, a hash of the benchmark's code, and the Xcode. A `beside=` line without that entry stays out. A session never
  builds: without the program the pair stays out, with one line. When the pinned program is built again from newer code, the
  second one has to be built again too: the weekly run does it before its session (`python3 scripts/build_mac_beside.py
  --for <list>`).

```
mac litert-lm litert-community/Qwen3-0.6B short-chat context-tokens=2048
mac litert-lm litert-community/Qwen3-0.6B short-chat context-tokens=2048 beside=v0.22.0
```

- The tag is the runtime's own release: `v0.22.0` LiteRT-LM (the engine library), `b13400` llama.cpp, `0.33.1` mlx-swift.
  The line stands right after its pinned line and has the same options (`validate_cells.py`). Tasks: `native-benchmark-*`,
  `short-chat` and `long-context-*`. No NPU or YNNPACK lines, and never the session anchor.
- The pinned line runs and is judged as without the pair. Then the second program runs twice and the pinned one once
  more: old new new old, each a launch of `runs=` runs with the line's cooldown before it. A slow drift of the machine
  meets both releases alike.
- LiteRT-LM's GPU lines with a prompt of 1,024 tokens or more (`long-context-*`, and `native-benchmark-<P>x<D>` from
  P = 1024) go on with old new, so each release has three launches. Counted from launches of one build on the M4 Max (GPU, most of them
  from the session of 2026-09-18), a slower release then shows in the prompt speed from about 6 %, with two launches a side
  from about 25 %. Its reply speed and llama.cpp's show from about 6 % either way; for LiteRT-LM on the CPU and
  for MLX Swift there is no count yet, and they stay at two. A campaign keeps the order of every pair in `beside_pairs.json`, so pairs of both lengths are read alike.
- The new release's records go into `…_beside<tag>.jsonl`, which appears whole and only for a pair that counts. The
  later launches of the pinned program stay in the campaign's `beside/` folder with the launches of a refused pair. No
  summary, page, anchor or alert reads that folder. `beside_pairs.json` has every pair: the launches in their order with
  their numbers, both programs, and what differs.
- A pair counts when the runtime is the one difference that matters (`scripts/mac_beside.py`). It is refused when both
  programs have the same version of the runtime or a version is unknown, when their measurement code differs, when the
  model, its file, the prompt, the context, the system or the build configuration differs, when a launch fails the
  spread check or a run of it ended badly (`scripts/run_flags.py`), and when two launches of one release differ by more
  than 5 % in decode (of three launches, the two that are furthest apart).
- A second program that was built here, as it always is for MLX, also needs the pinned one's build script, code of the
  benchmark, Xcode and SDK. The code is compared by the hash in `BUILD.json`, which `scripts/build_yardstick_mac.sh` writes
  beside each program it builds (`scripts/mac_build.py`): the protocol stamp of `yardstick version` does not move with every
  change of the code. A program without that file has no such pair. The new release's records name both programs, by their commit and their
  SHA-256, in `engineArtifact`. The pinned side is the program of every weekly line itself, never a copy built for the pair.
- Every other difference is a `NOTE` line of `BESIDE.txt`: the runtime's own parts that move with it (LiteRT-LM's Swift
  package, mlx-swift-lm), the other engines in the second program, its Xcode, a prompt that is a few tokens longer, and
  programs that used the CPU beside the launches of one release only.
- The second program keeps LiteRT-LM's caches in a folder of its own that goes after the pair, so neither release reads the
  other's. After a run that was killed, the next one takes that folder away. The first launch of each release builds the
  caches. Only warm runs are compared.
- A release that does not run costs its own pairs. A launch of a pair may take three times as long as the pinned line's own
  launch and a minute more. After two pairs of a session that a launch of the new release ended, and none that counted, its
  program is not started again in that session (`program-failed`), and the pairs of the other runtimes go on. A wide
  spread or a warm machine does not count as such an end.
- A pair never holds up the pinned lines. A refusal is a line of `BESIDE.txt`, never of `FAILURES.txt`; no part and no
  rung waits for one; all pairs of one run together take at most 51 minutes, or the `beside_minutes` of the
  part in `ops/dashboard-v1/schedule.json` (the runner's `BENCH_BESIDE_MINUTES`). A pair adds three launches
  to its line: about 2.5 minutes for a small model, 4.5 for Gemma 4 E4B and Qwen3 4B, 5 to 8 for the 26B to 35B models.
  One with three launches a side adds five: about 4, 7.5 and 8 to 13 minutes. The 51 minutes hold every
  pair of one newer release in the page's text parts (`dashboard-text-v1-mac-{t,u,a,b}.cells`; the longest, u with
  LiteRT-LM, takes 46.6 minutes) and 10 % more. The other lists would take longer, with prompts up to 31,744 tokens and
  cooldowns of 300 s: all pairs of one LiteRT-LM release take more than an hour and a half in the longest rungs. There the pairs
  run that fit, in the order of the list. A pair that finds no time left is refused as `no-time`, and the pinned lines go
  on. A sitting whose list has pairs gets that much more time in the Mac's queue.
- `beside-pair` in the session check ([session-check-v1.md](session-check-v1.md)) holds a session whose
  `…_beside<tag>.jsonl` is not the half of a pair that counts.

On Android a beside line names the release's side build with the same label, `engine-build=<tag> beside=<tag>`, or on
a LiteRT-LM GPU line the release's GPU build, `engine-build=<tag>-pregpu beside=<tag>`, and on a llama.cpp GPU line
its Snapdragon build, `engine-build=<tag>-snapdragon beside=<tag>`, whose records say `<tag>-snapdragon`. A llama.cpp
CPU line names the release, and each phone runs the file of it that its setting says (`android/phone-settings.json`), as for the pinned row
(`validate_cells.py` and `run_cell.py` refuse anything else): `android/bench/run_campaign.py` runs it from
`{ENGINES_DIR}/<build>` like any side build, its captures get a name of their own (`capture_stem` … `__beside<tag>`),
and the session's pin check stamps the tag only when the tools and every `so_files` library match that build's
`android/engine-pins.json` entry (llama.cpp's launchers are byte-identical across releases; the libraries tell
them apart) and the entry is of that release (`engine_version`). `conditions.engineBuild` names the build.

`scripts/version_trigger.py` writes the beside lines of a new release on a person's word ([releases/README.md](../releases/README.md),
"Version trigger"). On the phones every line of the weekly table gets one, and every `native-benchmark-1024x256` line of the
other lists of a phone's week, whatever the list and the model; the stress list, the NPU lines and the text lines of the
other lists wait for the pin move. llama.cpp's GPU lines get theirs in any list of a phone's week but the stress list, the
text lines too, for the models that the phone names in `gpu_lines`. Only the llama.cpp archives that the phones' lines run by
their settings are downloaded and entered; a phone whose file the release does not have is left out of the line
(`exclude-on=<phone>:release-without-this-phones-file`), and the others run it. A line that a phone has no time for in its week has
`exclude-on=<phone>:no-time-in-the-week` there. Records of a beside line never enter the pinned row, its medians, the session's
anchor or the regression alert (`render_dashboard.is_beside_capture`). When LiteRT-LM's pin moves to the
release, `scripts/pin_bump.py` takes its beside lines out. For the other runtimes nothing does that: take them out in the commit
that moves the pin. The records stay.

### LiteRT-LM on the Mac's GPU: the released library and the Metal build (`engine-build=<release>-metal`, 2026-12-23)

LiteRT-LM's release for the Mac brings a library that runs its GPU work on WebGPU; the arm `litert-lm` is that library. The same
source, built with `--config=macos_arm64 -c opt --//runtime/executor:gpu_accelerator=metal`, gives a library that runs on Metal. Both
stamp the release's tag as `engineVersion`, and the program writes `runtime` `litert-lm` for both. Which one ran stands in
`engineArtifact`: the words of the program's `engine-pins.json`, with the build's flags.

- In the summary and in every table such a record is the arm `litert-lm-metal` (`build_summary.record_arm`), so its runs never enter the
  released library's medians, sessions, orders or history, nor the other way round. The record itself stays as it was written.
- The engine column says which it is: "v0.21.0, Metal build of the release's source (the released package runs on
  WebGPU, which uses Metal underneath)".
- A line of a cells file asks for it with the release and `-metal`. It is a cell of its own, and its capture file ends in the build's name:

```
mac litert-lm litert-community/gemma-4-E2B-it-litert-lm native-benchmark-1024x256 context-tokens=2048
mac litert-lm litert-community/gemma-4-E2B-it-litert-lm native-benchmark-1024x256 context-tokens=2048 engine-build=v0.21.0-metal
```

- `scripts/bench_matrix_mac.sh` runs that line only with a program whose `engine-pins.json` names this build
  (`python3 scripts/mac_program.py --litert-build <engine-pins.json>`). With any other program the line is SKIPPED with its reason, so
  the released library is never measured under the build's name. One program holds one library, so the two lines need two runs with two
  programs (`YS_BIN`). A line without `engine-build=` runs in either program; its records say which library ran, and with the build's
  program they fill the build's cell and never the released library's. Its capture file follows the program too: with the build's it is
  the file of the line with `engine-build=`. So the build measures its cell once where a list holds both lines, and the released library,
  run later into the same folder, still finds its own cell to do.
- The weekly look for regressions (`ops/autopilot/regression-watch.json`, `subject_arms`) reads the released library alone.
- A comparison of one's own (`./bench compare`) runs one program and keeps the name `litert-lm`; its report says when that program
  holds the Metal build.

## Core AI arm (v3, 2026-10-08): the stock arm

A second Core AI arm runs Apple's own toolchain end to end: bundles made by Apple's export pipeline
(apple/coreai-models `bd3c539`, unchanged, each model's default recipe, context 2048), which include
Gemma 4 E2B / E4B since #332 moved their per-layer embeddings to `auxiliary_assets`, run by Apple's
static-shape engine through `llm-runner`'s call sequence on the Neural Engine (no public option
picks another compute unit). Rows `core-ai core-ai/<model>-stock-ctx2048 … backend=ane` stamp
`core-ai-ane` and never pool with the own-export rows below (`core-ai`), which stay as they are. Mac part `c` runs all five stock exports
and LiteRT-LM NPU for Gemma 4 E2B on the 1K text and forced tasks. See
[docs/coreai-arm-v1.md](coreai-arm-v1.md).

## Core AI arm (v2, 2026-09-08)

### Why v1 left it out

- The v1 rule for an arm was "a published artifact for every model in the
  set". Apple ships no Core AI bundle for any of the five; the bundles were
  our own exports, and only the Qwen3 0.6B one was staged on the phone
  (measured 2026-08-26). Gemma 4 E2B/E4B additionally need
  `EngineOptions.staticInputBuffers`, which is not in Apple's released
  `coreai-models` (0.1.0, 0.2.0): they run only on our patched engine
  (`COREAI_STATIC_INPUTS`, `methodology/core-ai-arm-provenance.md`), so that
  half of the arm was not independently reproducible — the
  `environment.lock.json` caveat.
- On the Mac the harness had no protocol-identical Core AI path at all: the
  only wrapper was Apple's external `llm-benchmark` binary
  (`scripts/coreai_mac_wrapper.sh`), which runs its own synthetic
  prefill/decode with its own timing and no `--context-tokens`. A number
  from it could not sit in the same short-chat table as the other arms, and
  the importer says so in every record's provenance note.
- The recurring job was sized as one device per firing with a person
  reviewing each morning; a fourth arm whose rows would mostly fail at load
  (nothing staged) adds review lines without adding measurements.

### What changed for v2

- The Mac and iPhones use local 1.7B exports under `core-ai/qwen3-1.7b-gpu`.
  These files are unpublished. The Mac records the hash and size in `session_provenance.txt`.
  The Mac also runs 0.6B and 4B. The iPhones run 0.6B and skip the missing 4B bundle.
- Finding while staging (2026-09-08): the macOS-26-era 0.6B export behind
  the catalog id `core-ai/qwen3-0.6b-gpu` — the bundle the phone's
  2026-08-26 rows ran, `main.hash` `17cfae91…` — decodes garbage on the
  `coreai-models` 0.2.0 engine: every run's `outputSample` is
  `[nodeelehandlinghandling…`, on the phone in August and on the Mac today
  (1127 tok/s warm — the speed of degenerate generation, not a measurement).
  The 27-era re-export of the same 4-bit dynamic recipe (`macos/`,
  `main.hash` `9752caf7…`) decodes coherent text at 538 tok/s on the Mac, and
  a local 2026-08-17 export at 314 tok/s; the card's "2.2× slower" was the
  price of correctness. The dashboard rows therefore use a new catalog id,
  `core-ai/qwen3-0.6b-4bit-gpu` ("INT4 (dynamic, 4bit; macOS-27-era
  export)", folder `qwen3_0_6b_4bit_gpu`), on both platforms; the old id
  stays in the catalog with the note so the August rows keep their identity,
  and those rows should be read as not valid. The 1.7B and 4B exports decode
  coherent text (checked the same way).
- The Mac yardstick now links `CoreAILM` and runs `CoreAIRuntime` — the
  same adapter the iOS app ships, the same prompt, token budget, cooldowns,
  gate and record as every other arm (`ios/BenchmarkApp/project.yml`
  yardstick target; `scripts/bench_matrix_mac.sh` sends core-ai prompt
  tasks through yardstick and keeps the `llm-benchmark` wrapper for
  `native-benchmark-*` cells only). No record-schema change: the row is a
  `core-ai` row like the 2026-08-26 iPhone rows.
- Bundles are side-loaded once and stay (Mac: `~/.cache/edge-llm-bench/CoreAIModels/`,
  or `BENCH_COREAI_MODELS_DIR` — a local directory outside iCloud Drive, since
  evicted files fail to open headlessly (docs/OPERATIONS.md, Known limits); phone: the app's
  `Documents/CoreAIModels/<folder>/`), the staging recipe is below. A bundle
  that is not staged stays an empty place with its reason (the Mac runner logs
  `SKIPPED … reason=coreai-bundle-not-staged`), never a number.
- The Gemma 4 rows stay in the file as
  `exclude=ple-bundle-needs-engine-patch`. The reason is the
  datum (`failed-runs-stay`); when Apple publishes the static-input API or
  the patch lands upstream, the two rows per platform flip to active with
  no redesign of the set.
- The table gained a bandwidth-utilization column (`bw`, `scripts/render_dashboard.py`):
  decode tok/s × bytes per token ÷ the device's memory-bandwidth ceiling.
  Ceilings are cited per device in `devices/memory-bandwidth.json` (Mac
  Studio: Apple's 546 GB/s; Galaxy S26: 84.8 GB/s derived from Qualcomm's
  "LP-DDR5x up to 5300 MHz" and marked `~`; iPhone 17 Pro: a 76.8 GB/s
  estimate from a third-party LPDDR5X-9600 figure, marked `~`). Bytes per token come from
  `models/artifact-bytes.json` (`scripts/artifact_bytes.py --refresh` reads
  whole-artifact sizes from the Hub): the artifact's weight bytes minus the
  tables a decode step gathers instead of streams — Gemma 4's per-layer
  embedding table (1.6–3.0 GB of every Gemma 4 artifact: `per_layer_token_embd`
  in the GGUF, `embed_tokens_per_layer` in the MLX safetensors, the
  `per_layer_embedder` section of the `.litertlm`), a LiteRT bundle's separate
  int8 input-embedding table, and its audio/vision/drafter sections
  (`scripts/artifact_streamed_bytes.py` reads the containers; the numbers and
  the rule per entry are in the registry). Tied embeddings stay counted as
  the LM head. Without that subtraction the Gemma 4 rows read above 100%.
  For ONNX Runtime, the tables and the page count the files in the model folder
  even when the summary keeps only the folder name.
  An own-export arm next to published-artifact arms is readable only when the
  recipe is visible in the number: a 4-bit and an 8-bit artifact of one model
  are different byte counts, and the column shows that instead of hiding it
  in tok/s. It is an estimate, never a bus counter and never a ranking.

### First v2 session (Mac Studio, 2026-09-08)

Run through the recurring job (`./bench dashboard-job m4max --once`,
campaigns `2026-09-08-dashboard-v1-m4max-anchor-mac` and
`2026-09-08-dashboard-v1-m4max-mac`), admitted on its anchor (nominal, 1.045
of the newest admitted session's anchor; the payload's own anchor 0.959 of
the probe), 18 of 18 active cells with records, 4 runs each (anchor 3), every
run at thermal nominal, 1 h 04 min from anchor to close. The three Core AI
cells ran like any other arm: coherent output (the `DEGENERATE` gate passed
on every cell), warm spreads of 1.5 / 1.1 / 0.5 %, and the bundle identity
of each in `session_provenance.txt`. Their warm medians and bandwidth
readings, single-arm facts: Qwen3 0.6B 533.6 tok/s (bw 32.8 %), Qwen3 1.7B
310.9 tok/s (55.1 %), Qwen3 4B 158.9 tok/s (65.9 %). Notes the session
carries: the five llama.cpp cells recorded their runs and then aborted at
exit as before (`FAILURES.txt`, the b8999 Metal-teardown defect; rows
stand), and the LiteRT Gemma 4 E4B cell was gate-retried on a 30 % warm
spread and its retry kept at 41.9 % (`FLAGGED.txt`, ⚠ in the table): in
both captures one warm run of four stalled (70 and 58 tok/s against 100,
with the p95 inter-token latency doubled) while the other runs matched the
2026-09-05 session's 100 tok/s. This was the first sitting run side by side
with an adb transfer. Whether host traffic caused the
stalls is not established — the same cell had no stall on 2026-09-05 with
nothing running alongside. A targeted retake (anchor + that cell) in a quiet
window is the design's remedy if it recurs.

The iPhone's first automatic firing (2026-09-09 05:30) ran the v2 file with
the old app and no Core AI folders staged: the 0.6B cell failed with
`not_in_catalog` (the installed app predates the new id), and the 1.7B / 4B
cells fell in the window after the phone stopped accepting launches at 06:42
(`docs/dashboard-recurring-job-v1.md` §8, the two gaps). The app has since
been rebuilt from the command line with the two memory entitlements
(`xcodebuild … -allowProvisioningUpdates DEVELOPMENT_TEAM=… PRODUCT_BUNDLE_IDENTIFIER=com.daisukemajima.llmbench`,
`.build/dd-ios`). It was installed and the three folders staged over USB on
2026-09-09 13:30 (the upgrade kept the app's data container; 0.6B 27 s,
1.7B 37 s, 4B 152 s), and a functional launch of the 0.6B cell decoded
coherent text at thermal nominal — so the phone's three Core AI rows can run
at its next sitting.

Retakes of the lost cells on 2026-09-09 (campaigns
`…-iphone17pro-retake-*` 13:47–14:33 and `…-retake2-*` 16:13–17:17, both
stopped by hand at a cell boundary; both admitted on
their anchor) recorded the Core AI 0.6B (the new id) with coherent output at
169 tok/s warm, and found two things: the published 1.7B phone bundle
(`mlboydaisuke/qwen3-1.7b-CoreAI-official` `ios-gpu/`) fails to load with
`unsupportedEngineVariant("Variant 'coreai-pipelined' incompatible with
model structure")` — it is not the pipelined-engine structure the catalog id
forces, so the phone's `qwen3_1_7b_gpu` folder is being replaced by an h18p
compile of the same 2026-08-18 export the Mac row runs (one export, both
platforms); and the MLX Gemma 4 E2B repo is no longer on the phone (freed
on 2026-09-06) and its in-app download stalled at 0 % for 35 minutes, so it
will be staged over USB from the host's Hub cache instead. The remaining
cells are listed in `matrices/retakes/2026-09-09-iphone17pro-remaining-3.cells`.
To finish the retake from any session, with the phone on USB and idle:

```bash
UDID=<device-id>; APP=com.daisukemajima.llmbench
# 1. the 1.7B phone bundle = h18p compile of the Mac row's export (replaces the HF ios-gpu folder)
xcrun devicectl device copy to --device $UDID --domain-type appDataContainer --domain-identifier $APP \
  --source <staging folder>/qwen3_1_7b_gpu_from-mac-export --destination Documents/CoreAIModels/qwen3_1_7b_gpu
# 2. the MLX Gemma 4 E2B repo from the host's Hub cache (HFDownloader short-circuits on a non-empty dir)
xcrun devicectl device copy to --device $UDID --domain-type appDataContainer --domain-identifier $APP \
  --source ~/.cache/huggingface/hub/models--mlx-community--gemma-4-e2b-it-qat-OptiQ-4bit/snapshots/b7a34a6d76bbebebe700ffe68b57c97a4e3c3622 \
  --destination Documents/models/mlx-swift/mlx-community__gemma-4-e2b-it-qat-OptiQ-4bit
# 3. the remaining 9 cells + anchor, as their own admitted session (about 2 h)
./bench dashboard-job iphone17pro --once --cells matrices/retakes/2026-09-09-iphone17pro-remaining-3.cells --suffix=retake3
```

(`devicectl` copies are serialized, one at a time; the snapshot dir holds symlinks into
`blobs/`, which `copy to` follows.)

### Bundles per row

| Row | Bundle (engine `coreai-pipelined`, dynamic export) | Weight bytes | On the Mac | On the iPhone |
|---|---|---|---|---|
| `core-ai/qwen3-0.6b-4bit-gpu` | `mlboydaisuke/qwen3-0.6b-CoreAI-official` `macos/qwen3_0_6b_4bit_dynamic.aimodel` (the 27-era re-export, `main.hash` `9752caf7…`; "INT4 (dynamic, 4bit; macOS-27-era export)") | 335,678,144 | `~/Documents/CoreAIModels/qwen3_0_6b_4bit_gpu/`, AOT h16c | `qwen3_0_6b_4bit_gpu/`, a compile of the same `.aimodel` for the phone's chip; a folder `qwen3_0_6b_gpu` is the retired macOS-26-era export that decodes garbage |
| `core-ai/qwen3-1.7b-gpu` | local export `qwen3_17b_gpu_dyn` (2026-08-18, `main.hash` `5f58dce7…`); the published `mlboydaisuke/qwen3-1.7b-CoreAI-official` `ios-gpu/` bundle does not load as `coreai-pipelined` (above) | 968,606,951 (Mac export) | `qwen3_1_7b_gpu/`, AOT h16c | `qwen3_1_7b_gpu/`, a compile of the same export for the phone's chip |
| `core-ai/qwen3-4b-gpu` | `mlboydaisuke/qwen3-4b-CoreAI-official` `macos/qwen3_4b_4bit_dynamic.aimodel` (compiled 2026-06-11) | 2,263,457,254 | `qwen3_4b_gpu/`, AOT h16c | `qwen3_4b_gpu/`, a compile of the same export for the phone's chip (about 1.6× the Mac size on device) |
| `core-ai/gemma4-e2b-gpu`, `core-ai/gemma4-e4b-gpu` | `mlboydaisuke/gemma-4-E2B-CoreAI`, `-E4B-CoreAI` (`_tbl` decode graph + PLE tables) | — | excluded | excluded |

### Staging recipe

Mac (once; the folders persist across sessions; `xcrun coreai-build` is in
the Metal toolchain of the Xcode 27 beta):

```bash
D=~/.cache/edge-llm-bench/CoreAIModels; mkdir -p $D   # local, outside iCloud Drive
# 0.6B and 4B from the Hub (the `macos/` folders), 1.7B from the local export
hf download mlboydaisuke/qwen3-0.6b-CoreAI-official --include "macos/*"
hf download mlboydaisuke/qwen3-4b-CoreAI-official   --include "macos/*"
# per bundle: <folder>/{metadata.json, <name>.aimodel/, tokenizer/}, then
xcrun coreai-build compile $D/<folder>/<name>.aimodel --output $D/<folder> \
    --platform macOS --preferred-compute gpu --architecture h16c
# and point metadata.json "assets.main" at <name>.h16c.aimodelc
```

iPhone (a human step, USB — a multi-GB push over Wi-Fi dies; the app id is
the one in `ops/dashboard-v1/schedule.json`):

```bash
xcrun devicectl device copy to --device <udid> --domain-type appDataContainer \
    --domain-identifier <app> --source <folder> --destination Documents/CoreAIModels/<folder>
```

Each phone bundle is `xcrun coreai-build compile … --platform iOS --preferred-compute
gpu --architecture <chip>` of the export the Mac row runs, with `assets.main` repointed.
The chip is h18p for the iPhone 17 Pro and h19p for the iPhone 18 Pro. With an h18p file on
an iPhone 18 Pro the load can end with `incompatibleCompiledAssetArchitecture`, and the row
has no number.
Staging is one `copy to` per folder over USB (`qwen3_0_6b_4bit_gpu`, `qwen3_1_7b_gpu`,
`qwen3_4b_gpu`). Until a folder is staged its row fails at load on the
phone and stays in the table as the datum.

### Mirai precheck (github.com/trymirai, 30 minutes on 2026-09-05)

Facts, read from the repositories and model cards:

- Engine `uzu`: Rust, MIT, about 1.7k stars, weekly releases (0.5.23 on
  2026-09-03). Backends `metal` and `cpu`; targets macOS and iOS; Windows,
  Linux and wasm marked "in progress"; no Android target (the site says
  "Soon").
- Bindings for Swift, Python and TypeScript. A Homebrew CLI (`mirai`) with a
  `bench` subcommand (model path, task file, output path — the task format
  is not documented in the README) and an OpenAI-compatible server.
- Own model format. The converter `lalamo` (Python/JAX, MIT) carries specs
  for Gemma 4 E2B/E4B and their `-it` variants and for Qwen3 0.6B / 1.7B /
  4B / 8B / 14B, so the v1 set is convertible in principle.
- Published artifacts (Hugging Face org `trymirai`, 25 models): Qwen3.5
  0.8B–9B, Qwen3.6/3.8 27B and the LFM2.5 family, each in an "M" (4-bit
  asymmetric integer, group 32, Hadamard rotations) and an "L" quantization.
  Nothing for Gemma 4 or Qwen3.
- Model cards carry the base model's license (Apache-2.0 for the Qwen ones).

What a Mirai column would take: artifacts for the five models (converted with
`lalamo` as disclosed own-conversion rows, or published
ones), a new arm (Mac first through the CLI, the external-binary pattern
Core AI uses; iPhone through the Swift package), and a check of what `bench`
actually measures before any of its numbers sit next to the other arms'. Apple-only, so
no Android column.

## Long-context column, Mac leg (2026-09-18)

Open question 3 ("second task") measured on the Mac for the five models, on
LiteRT-LM cpu / LiteRT-LM gpu / llama.cpp, at prefill ≈2K / decode 256, with
the KV allocation as a third axis — cells file `matrices/dashboard-longctx-v1.cells`,
campaign `results/raw/2026-09-18-dashboard-longctx-v1-m4max-mac/` (NOTES.md
there has the full table, the cold regime and the probe evidence).

- Task `long-context-2048-gen256`: the forced-output long-context prompt at
  27 filler blocks — 1,986 Qwen3 / 1,637 Gemma-4 tokens as the engines count
  them — with a 256-token budget. The p=1024/g=256 protocol cell stays as it is;
  this is the deeper column beside it.
- Allocation ladder `context-tokens=` 2304 / 4096 / 8192 per (arm, model):
  LiteRT-LM `maxNumTokens`, llama.cpp `n_ctx`. Round mode on the Mac runner
  (`ROUNDS=8 RUNS=2`, order reversed on even rounds) so each allocation is
  measured next to its partners in every round; warm median of 8, every run
  thermal-nominal, session anchor 0.985 of the 09-14 reference.
- The Mac now has a `litert-lm-cpu` arm (`yardstick --litert-backend cpu`,
  `backend=cpu` on a mac litert-lm row) with the same record spelling as
  Android; the LiteRT 1.7B CPU row uses the card's CPU file (dynamic INT8,
  catalog id `litert-community/Qwen3-1.7B/int8`), the GPU row the wi4b32 build.

What the column says, per arm — the change of decode at depth when only the
allocation moves, 2304 → 4096 → 8192 (warm median of 8; absolute rates are in
the campaign's per-arm ladders):

| arm | Qwen3-0.6B | Qwen3-1.7B | Qwen3-4B | Gemma 4 E2B | Gemma 4 E4B |
|---|---|---|---|---|---|
| LiteRT-LM gpu (Metal-backed) | −2 % / −18 % (wi4b32 file) | −1 % / −13 % | — (see below) | −0 % / −12 % | −0 % / −9 % |
| LiteRT-LM cpu (XNNPACK) | −25 % / −60 % (wi4b32 file) | +1 % / +1 % (INT8 file) | — | −8 % / −22 % | −6 % / −21 % |
| llama.cpp (Metal) | +0 % / +3 % | +1 % / +0 % | +1 % / +0 % | −0 % / −1 % | +1 % / +1 % |

Reading (single-arm facts):

- LiteRT-LM decode at a fixed filled length falls with the *allocated* KV on
  both backends of this Mac — what gemma-3-270m showed on the CPU
  holds on the dashboard bundles, and the GPU pays too;
  at 4,096 the GPU is within 2 % of 2,304 while the CPU already loses 6–25 %.
  Prefill follows the same shape (GPU −12 to −36 %, CPU −23 to −50 % at 8,192).
- Which bundle pays is an export property: the Qwen3-1.7B dynamic INT8 file
  is flat in rate and in resident memory across the ladder (its KV is sized at
  export; `maxNumTokens` does not resize it), the wi4b32 and Gemma 4 bundles
  grow with the allocation.
- llama.cpp is flat on all five (±3 %): attention over the filled length.
- The dashboard's Qwen3-0.6B / Qwen3-4B LiteRT files (`mixed_int4`) are
  `exclude=` rows: a 2,048-entry KV (`Prefill input length exceeds available
  state entries (remaining capacity: 2048)`), and a `maxNumTokens` above it
  is neither clamped nor refused — at 8,192 the run reports a normal-looking
  270 tok/s while the engine logs 10,666 "Invalid decode and sample result"
  warnings. The 0.6B row runs the repo's wi4b32 file (a different recipe,
  disclosed in the id); 4B has no runnable published LiteRT file for this
  task. That is open question 7 below.
- Gemma 4 E2B on the GPU arm stops at 77 / 93 tokens (EOS) at 2,304 / 8,192
  and fills 256 at 4,096 — greedy output differs with `maxNumTokens` on that
  path; recorded, not investigated.

### Long-context column, S26 leg: the two open cells (2026-10-12)

The S26 leg (`results/raw/2026-09-2*-dashboard-longctx-v1-s26-android-*`) left
two LiteRT-LM cells open; both were measured on 2026-10-12 with v0.16.0
`litert_lm_advanced_main`, screen off, no reboot
(`results/raw/2026-10-12-catalog-x2-s26-android/README.md`):

- GPU decode at a constant answer length. Under `long-context-2048-gen256`
  Gemma 4 E4B refused the lorem blocks in 50–61 tokens and E2B stopped at 93
  tokens at 8,192, so the new task `long-context-2048-gen256-noref` keeps the
  27 blocks with a tail that calls them filler: every answer is 256 tokens,
  0 `Invalid decode`. From 2,304 to 8,192, E2B decode stays within ±1.2 %
  (warm 25.6 / 25.8 / 25.3 tok/s, 6 rounds); E4B is within 3 % at 4,096 and
  3.9–5.0 % lower at 8,192 (cold, two sittings of 4 rounds, never pooled).
  Prefill falls 31 % (E2B) and 19 % (E4B) at 8,192.
- CPU per-op profile (E2B, `--enable_profiling`, prefill 1,024 / decode 256):
  the attention batch matmul `Batch Matrix Multiply (NC, F32, QC8W)` over the
  rank-4 INT8 KV cache grows 4.73 → 6.55 → 16.98 ms per decode step at
  2,304 / 4,096 / 8,192, with Softmax, `SELECT_V2` and the INT8 `Convert`
  beside it; the weight GEMVs stay flat to 4,096. `--max_num_tokens=1280`
  with the 1,024-token prefill is refused at prepare (exit 13).
- Every GPU launch is `cpu-capped` and pools, marked ◇ (fairness rules §13;
  `scripts/longctx_ab_report.py` keeps such records); the
  three sittings' anchors were admitted (1.003 / 1.000 / 1.015).

## Second task in the weekly set: p1024 / d256 / ctx 2048 (2026-10-06)

Open question 3 is answered for the weekly job: since 2026-10-06 every sitting
measures the protocol cell `long-context-1024-gen256` beside `short-chat`.

Rows. Every active `short-chat` row on LiteRT-LM, llama.cpp and MLX has one
`long-context-1024-gen256` twin with the same model id, `backend=`, `file=` and
`cooldown=`, placed after its model block's short-chat rows, in the same arm
order: 45 rows, 15 per platform. A twin carries no `anchor=` / `runs=` — the
session anchor stays the short-chat cell, and the 0.6B anchor model's 1024 row
is an ordinary payload row (on Android it sits in the part qwen06, where that
model's file is pushed). An `exclude=` short-chat row keeps its reason on the
twin (iPhone MLX Gemma 4 E4B, `app-killed-at-model-load-sigkill`:
failed-runs-stay). Core AI has no 1024 rows. The Android storage halves
(`dashboard-text-v1-android-{qwen06,qwen17,e2b,qwen4b-short,qwen4b-long,b2}.cells`) carry the same lines as the
parent, each model's 1024 rows in the half that pushes its files. The
1024-only files `matrices/dashboard-longctx1024-v1.cells` (Mac + iPhone) and
`matrices/dashboard-longctx1024-v1-android-{a,b1,b2}.cells` hold the same
1024 lines with the session anchors in front, for a sitting that measures only
the second task (`./bench dashboard-job <device> --cells <file>`);
`android/bench/test_longctx1024.py` pins that the two sets carry identical
lines.

The task. `prompts/text/long-context-1024-gen256.txt`: 18 lorem blocks plus
the forced-output tail, byte-identical to the Swift task
(`LongContextTask`, `forceLongOutput`): about 1,339 Qwen3 / 1,106 Gemma 4
tokens with the chat template (the count is the engine's; each record's
`promptTokenCount` is the ground truth); output budget 256 (`budgets.tsv`).
The same text goes to every arm. Since 2026-10-19 the tail is the 2K ladder's
`-noref` sentence, under the same id and budget: "1K task tail (2026-10-19)"
below.

`context-tokens=2048` on every LiteRT-LM and llama.cpp row: the
protocol's context (`methodology/protocol-gemma4.md`: prefill 1024,
decode 256, context forced to 2048 for Gemma 4; the set uses the same
allocation for the Qwen3 rows, so one column is one allocation) —
LiteRT-LM `maxNumTokens`, llama.cpp `n_ctx`. On Android the option also
selects the engine path: a prompt task with `context-tokens=` runs
`litert_lm_advanced_main --max_num_tokens=2048 --max_output_tokens=256
--num_iterations=2` (`run_cell.context_prompt`), the only v0.16.0 path that
applies an output budget at all: the plain `litert_lm_main` used for short-chat
at the time accepts both flags (they are shared flag definitions) but never
reads them (v0.16.0 `runtime/engine/litert_lm_main.cc`). On that path
the 256-token budget did not hold. The `mixed_int4` Qwen3 bundles'
2,048-entry KV (open question 7) holds 1,339 + 256 tokens; the Qwen3-1.7B
INT8 file sizes its KV at export,
so `maxNumTokens` does not resize it, and its record's allocation witness
echoes the requested value (the S26 2,048-task sitting of 2026-09-23 read
2,304 / 4,096 / 8,192 at those three settings) — the witness is the setting,
not the cache size.

**2026-12-19.** Android LiteRT-LM short-chat on CPU and GPU now runs
`litert_lm_advanced_main --max_output_tokens=128 --num_iterations=1
--async=false --benchmark --benchmark_prefill_tokens=0
--benchmark_decode_tokens=0 --use_session=false`. The zero counts keep the
real prompt. On v0.21.0 the log includes thought text even when generation
stops before the answer. With `litert_lm_main` through v0.19.0, decode
rates covered the whole reply. They now cover at most 128 generated tokens.

MLX rows carry no `context-tokens=`. The yardstick's `MLXRuntime` has no
`prepareContext` (the `LLMRuntime` default is a no-op) and passes no KV
limit to `GenerateParameters`, so mlx-swift-lm grows its cache with the
sequence; the option would change only the record's `contextTokensConfigured`,
which on an MLX row is the runner's estimate (prompt characters / 3 + 16 +
budget + 512), not an allocation.

Reading the Android rows. One launch writes two records, iteration 1 (cold)
and iteration 2 (warm, a fresh Conversation on the loaded engine); the
Android headline regime stays cold. On this path the S26 GPU logs of
2026-09-20 all carry `GPU sampler unavailable. Falling back to CPU sampling`
(the sampler libraries do not load under `advanced_main`), so the GPU arm's
1024 decode includes CPU-side sampling; whether its short-chat launches on
the plain main sample on the GPU is not checked here. The first
1024 launch of a bundle and backend on a phone is a cache build (`firstEver`:
the context-prompt marker is keyed on the engine artifact and the
allocation) and drops out of the summaries like every cache build. The gate:
until 2026-10-06 the Android runner counted records, not launches — it
judged the newest three records (one and a half launches) and, on a flag,
quarantined three of the six, so the retry would have stood beside half of
the capture it replaced (found offline, before the weekly set carried such
a cell); `run_campaign.py` now quarantines both records of every
launch and judges the cold records (`cell_gate.py --basis cold`), and
`test_longctx1024.py` pins both. Whether the context-prompt path writes
engine caches of its own beside the bundles is not measured; the per-half
footprint the job logs at the first such sitting is.

Display. When the numbers exist, the 1024 cells sit beside the short-chat
cells as a second workload, not as a replacement. Today
`scripts/render_dashboard.py` puts one cell per model and arm in the grid —
the first task in file order, short-chat — and lists the 1024 cells only in
the per-cell detail table, without a task column; the renderer change is a
separate one.

Device time per weekly sitting (estimates, not measurements, 2026-10-06;
`ops/dashboard-v1/schedule.json` carries the last column until the first
sittings with the second task replace it):

| device | last sitting, minutes | 1024 cells | added, minutes | sitting, hours | `expected_hours` / `timeout_hours` (was) |
|---|---|---|---|---|---|
| Mac Studio (M4 Max) | 79 (2026-10-05) | 15 | 51, measured: the 15 cells of the 2026-10-06 1024-only sitting, cooldowns included | 2.2 | 2.2 / 4 (1.5 / 4) |
| Galaxy S26, three storage halves | 252 (2026-10-05) | 15 (a 9, b1 3, b2 3) | 224 (a 103, b1 64, b2 57); 288 with one gate retry per half and 10 % for thermal waits | 7.9 (9.0) | 7.9 / 15 (3.5 / 6) |
| iPhone 17 Pro, iPhone 18 Pro | about 150 (the set with every cell HOT-retried, recurring-job §3) | 14 (+1 `exclude=`) | 65 with every run nominal; 135 with every cell HOT-retried, as a plugged phone in a warm room does | 4.8 | 4.8 / 8 (2.5 / 5; the 18 Pro entry is new) |

How the numbers were made. Android: one launch = load + prefill + decode,
with the rates at depth from the S26's stored `long-context-2048-gen256`
launches at `context-tokens=2304` (the shorter 1024 prompt shortens prefill
accordingly; two iterations per LiteRT launch) and the load left over from
those launches' elapsed time; the cells with no such launch (LiteRT GPU
Qwen3, LiteRT CPU Qwen3-4B) take the load from their 2026-10-05 short-chat
launch and the short-chat decode × 0.9 (GPU) or × 0.75 (CPU) at depth with a
stated prefill rate. Add the cooldown and 2 s per run. A launch comes to 15–193 s on the S26. iPhone: the Mac’s measured run
times × the iPhone/Mac short-chat decode ratio ÷ 0.6 for throttling, the
runner's cooldowns (100 or 300 s), and 240 s plus a re-run per HOT retry.
Timeout = 1.5 × the estimate, rounded up to the hour. A phone that runs in
storage halves gets `timeout_hours` / 3 per half from the job
(`scripts/dashboard_job.py`, `attempt`), so its total is set by the longest
half: S26 half a ≈ 190 min → 15 h.

What it does to the week: a phone sitting that starts at 02:00 now runs into
the morning (S26, about 10:00),
holds the device hold for all of it, and absorbs the 05:30 firing — launchd
starts no second instance — so an iPhone's 05:30 slot moves to a night
without a phone sitting.

## Per-device exclusion (2026-10-07)

`exclude-on=<device key>[,<key>…]:<reason>` (another reason for other devices
follows after a `;`, in the same form) keeps a row in the file and takes it
out only on the devices it names by their `ops/dashboard-v1/schedule.json`
key: the Android runner skips it on the phone whose serial that key carries
(`SKIPPED.txt`: `CELL_SKIP <cell> exclude-on=<key> reason=<reason>`) and runs
it everywhere else, and both dashboards (`scripts/render_dashboard.py` and the
dashboard page, through `render_dashboard.exclusion`) show the reason in that
device's cell; `exclude=` stays the every-device form, and `validate_cells.py`
fails a key the schedule does not have, a key of another platform, a
non-Android row (the Mac and iPhone runners do not read the option), an anchor
row and a row that also carries `exclude=`. Follow each row's `exclude-on=` for the phone in use.
Check the separate model file size limit in `models/tracked-models.json`.

## CPU frequency cap line (2026-10-08, updated 2026-12-23)

A cell's runs on Android carry `cpu-capped` when the clock ceiling of a CPU the engine ran on
fell below its hardware maximum during the run (since 2026-10-07,
`methodology/fairness-rules.md` §13 cpu-cap-rule). For short-chat and all other tasks
on CPU arms outside the long-input exception below, a flagged run that started at or above 95 %
of the hardware maximum passes the cap check at any drop. For a lower or unknown start the
recorded drop must be at most 15 % (summary `cpu_cap_drop_pct`, limit
`render_leaderboard.CPU_CAP_MAX_DROP_PCT`). Without a free start or an exception, a missing drop fails this test.
The cell marks counted caps. If the cap alone keeps all runs out, the cell shows the
middle of these runs with a note and in no order (before 2026-12-23 it showed no number). The detail table's
`cpu capped >15 %` and `cpu capped, counted` columns count both kinds (`—` = caps not read,
records before 2026-10-07). The Android NPU and GPU arms count a capped run at any fall
(the next section's "CPU cap"). Android CPU arms also count capped runs at any fall for
long-input tasks, those whose fixed
input is 1,024 tokens or more: `long-context-*` (since 2026-12-20) and
`native-benchmark-<P>x<D>` with P at or above 1024 (since 2026-12-23, from a fixed release of each engine on;
`render_leaderboard.counts_at_any_fall`). The cell's number carries
`◇ cpu-capped, counted (long input), max drop D % (k of N runs)`, where D is the deepest
fall among the counted runs. On the Galaxy S26 all 30 Qwen3 0.6B long-context runs of a
2026-12-20 experiment (the records are not in this repository) exceeded 15 %, even with a wait for the phone to cool to its starting
temperature, and the stored `native-benchmark-1024x256` CPU runs of that phone fell past the
line in most sittings (counts in fairness rule §13).

In the 2026-10-08 comparison before and after the line from the same records (every
`matrices/dashboard-*.cells` file), four Galaxy S26 cells of the 2026-10-08 sittings moved:
the ONNX Runtime GenAI Qwen3 1.7B short-chat cell and the ExecuTorch Qwen3 1.7B and Gemma 4
E2B short-chat cells now have a number (3, 3 and 2 of 3 runs within the line, 4.9-14.2 %),
and the LiteRT-LM GPU Qwen3 0.6B short-chat anchor pools its run 1 (2.8 %; its three runs
then spread 5.3 %, ⚠). At the time every 1K cell of those sittings stayed without a valid run, as did the
ONNX Runtime GenAI Qwen3 4B short-chat cell (18.6 %). No other cell moved.

## NPU and Android GPU rows (Galaxy S26, 2026-10-07)

Arms. `llama.cpp-npu` runs llama.cpp on the Hexagon NPU (`--device HTP0`) and
`llama.cpp-gpu` on the Adreno GPU through OpenCL (`--device GPUOpenCL`), both
from the release's official Snapdragon asset; `litert-lm-npu` is LiteRT-LM on
the NPU through the Qualcomm dispatch. A cells row without `backend=` stays
the CPU arm `llama.cpp` (the pinned b8999) and runs exactly as before; the
three new arms are cells of their own (the dashboards key a cell on the
arm), so they displace no existing row.

Build and witness. `llama-b11469-bin-android-arm64-snapdragon.tar.gz` (release
b11469, 2026-10-07, a prerelease; sha256 `669e18399eb9…e310f065`, equal to the
release's published digest) unpacks to `bin/` (7 KB launchers) and `lib/` (the
engine: libllama, the ggml CPU / OpenCL / Hexagon backends, the v73–v81 HTP
libraries). `LLAMA_FLAVOR=snapdragon LLAMA_TAG=b11469
android/scripts/fetch_llama_android.sh` pins it in `android/engine-pins.json` as
`b11469-snapdragon`: the sha256 of `llama-cli`, `llama-bench` and seven libs
(`so_files`: libggml-hexagon, libggml-htp-v81, libggml-opencl, libggml-cpu,
libllama, libllama-cli-impl, libllama-bench-impl). On the phone it lives in
`/data/local/tmp/llmbench/engines/b11469-snapdragon/{bin,lib}`, never in the
flat directory of the pinned CPU build, whose libraries carry the same names
(`android/README.md`, "Side builds"). A cells row names it with
`engine-build=b11469-snapdragon`; the witness matches the tool's sha256 and
then every pinned lib on the phone, and any mismatch stamps `unknown (…)`
with the lib named. Records carry `engineVersion: b11469-snapdragon`,
`engineArtifact` = the tool's sha256 and `conditions.engineBuild`.

Pin. In October the CPU pin was b8999. The NPU and GPU lists stayed at `b11469-snapdragon`
while the pin moved to b12986 and b13368. On 2026-12-23 these rows moved to the Snapdragon build
of the pinned release, `b13368-snapdragon`. `scripts/validate_cells.py
--check-builds` (CI) stops a list that runs with another build and gives no
reason, and `--check-builds --write` moves the rows when the pin moves.

The regular GPU rows use `b13642-snapdragon`, with the exceptions below. Its asset holds Qualcomm's own
prompt kernels for this GPU (`lib/libadreno-opencl-kernels.so`, in the release's assets from b13400 on;
`docs/backend/OPENCL.md` at b13642). Its entry in `android/engine-pins.json` pins that library too. The
engine's log does not say at our settings whether it was loaded, so the runner looks into the engine's
memory map before the first timed pass and writes `conditions.gpuKernelLibrary`: `loaded`, or `not loaded`
with the flag `gpu-kernel-library-not-loaded`, and then no number counts the run. No field: nobody looked.
On this GPU b13642 computes the prompt of Q4_0, Q4_K, Q5_K and Q8_0 files with 8-bit activations unless told
otherwise (`ggml-opencl.cpp`, `ops/mul_mat_adreno.cpp`); b11469 and b13368 did so for Q6_K files only. It is
the maker's default, so the rows keep it. Three kinds of rows stay on the pinned release: the NPU's, because
only the GPU's kernels are the reason to go ahead; the weekly rows of Gemma 4 E4B on the GPU (its 4.98 GB
file), because the newer build has not started that file on this phone yet; and the long inputs (4K and 8K), because it has not run a prompt of
that length here. Lists that run only once keep the release they are measured on: `nights-1225-s26-gpu-first`, `s26-gemma-4-e2b-gpu-by-day`.
So one table of the Galaxy S26 shows llama.cpp in several builds, and each number names its own.

Settings. A side build runs with the official wrapper's defaults
(`scripts/snapdragon/run.py` of its own release: the settings the vendor
intends), not the bare binaries': the chat tool `-ngl 99 -fa on -ub 1024`;
llama-bench with `-ub 1024` on the NPU only and flash attention left at
llama-bench's auto; `GGML_HEXAGON_DEVICES=HTP0` on the NPU. Two values changed
between releases, so they stand beside each build in `android/engine-pins.json`
(`script_settings`):

| Release | `-t` | `GGML_HEXAGON_OPPOLL` (read by the NPU code only) |
|---|---|---|
| b11469 | 6 | 1: poll without a limit |
| b12986, b13098, b13132 | 6 | not set |
| b13368, b13642 | 4 | not set |

Where it is not set, these engines poll for up to 50 ms and then sleep, if the
phone's driver can read without blocking; else they sleep at once
(`ggml-hexagon.cpp`, the same from b12986 to b13368). A build
without this entry is not launched on the GPU or the NPU. `fetch_llama_android.sh`
reads both values from the script of the release it fetches.
Added here: `-ngl 99` on llama-bench too (every layer on the device, which is
what the arm says), an OpenCL program cache per build
(`GGML_OPENCL_KERNEL_CACHE_DIR=<build>/clcache`; left unset, b11469 keeps one
cache for every build under `$TMPDIR/llama.cpp/cl-cache`), and `-lv 4` before
`--device` on the chat tool (below). Records stamp `conditions.threads`,
`flashAttn`, `ubatch`, `hexagonOpPoll`, `nGpuLayers`, `ggmlDevice` and the
whole `engineCommand`. The CPU arm keeps `-t 4` and its command. The first
device smoke of the build (2026-10-07) ran the binaries' bare defaults, one
launch per form; the rows use the wrapper's.

The same file in a CPU row (`engine-build=<tag>-snapdragon` without `backend=`): the CPU arm's
command, `-t 4` included, plus `-ngl 0 --device none`, because the file brings the GPU's and the
NPU's backend. `script_settings` is not used there. Text tasks also get `-lv 4`: the engine then
names each of its buffers, and the record keeps these lines (`conditions.backendRegistered`). A run
in which the weights, the KV cache or a graph's memory lie anywhere but on the CPU carries
`backend-not-registered`, and no number counts it. `offloaded 0/29 layers to GPU` is not used as
evidence: it repeats the flag. llama-bench writes no such log; its JSON has to name the device
`none` and 0 layers. A log that names no place for the weights or for the graphs is no sign that
anything left the CPU: the run counts, and its record says so (`conditions.backendNotKnown`, no
`backendRegistered`).

Quantization. The same unsloth Q4_K_M GGUF files as the CPU arm's rows (the
OpenCL and Hexagon backends of b11469 run Q4_K, Q5_K and Q6_K tensors).

Registration lines. A launch counts as the arm's only when the engine says it
ran on the device. The chat tool: its `using device <device>` line, a model
buffer of that device (`HTP0` / `OpenCL model buffer size = …`) and
`offloaded N/N layers` — b11469's llama-cli prints them only at `-lv 4` set
before `--device` (it logs errors only by default, ggml and llama INFO lines
sit at verbosity 4 in its logger, and it loads the backends while it parses
`--device`). llama-bench silences llama's log: its JSON's `devices`,
`n_gpu_layers` and `backends` (with `gpu_info`, `flash_attn`, `n_ubatch`) are
the witness; the build registers both backends on every run, so `backends`
alone says nothing. The lines go to `conditions.backendRegistered`. A launch
without them — none, another device's, fewer than all layers — is flagged
`backend-not-registered`, stays in raw, is a failed launch (`FAILURES.txt`)
and pools into no number (`results/summary/device-runs.csv` column
`backend_registered` false; `render_leaderboard.arm_row`).

Text check. The chat tool's reply (after its echo of the prompt, with the
`-lv 4` log lines taken out) goes through the same text check as the LiteRT-LM
1K rows (text-check-rule, `methodology/fairness-rules.md` §12). The CPU arm is
not text-checked, as before.

Memory. `memoryMedianResidentMB` / `memoryPeakResidentMB` are the host
process's VmRSS / VmHWM; the device's buffers (weights, KV cache and compute
in HTP0 or OpenCL memory) are outside them, and the records' `rssBasis` says
so. On the 2026-10-07 smoke (Qwen3 0.6B short-chat) the NPU launch's VmHWM was 217 MiB while llama.cpp's own breakdown put
880 MiB in HTP0 (406 weights, 448 KV, 26 compute).

Cache build (GPU). The first chat launch on a build's empty OpenCL program
cache compiles the programs at load (17.7 s on that smoke; 0.04 s from the
cache on the next launch) and is labelled `firstEver` like LiteRT-LM's GPU
cache builds: one marker per (model, arm, build), and a cache directory
without a program relabels the next launch whatever the markers say.
llama-bench compiles at load as well but times after its own warmup run, so
its launches are not labelled. The NPU keeps no compile cache.

CPU cap. The 15 % line of the cpu-cap-rule does not apply to these arms
(2026-10-08, `methodology/fairness-rules.md` §13, "The
accelerator arms"): `render_leaderboard.CPU_CAP_EXEMPT_ARMS` = `llama.cpp-npu`,
`llama.cpp-gpu`, `litert-lm-npu`, `litert-lm-gpu`, `executorch-vulkan`,
`executorch-qnn`, the arms whose engine places the model on the NPU or the GPU.
The runner reads and flags the caps as on every arm; a flagged run pools,
counted, whatever the fall, and the number carries `◇ cpu-capped, counted
(accelerator arm), max drop D % (k of N runs)`, D the largest
`cpu_cap_drop_pct` among those runs. On the S26 an NPU load took both
clusters' ceilings down 9-16 s into a launch (`devices/galaxy-s26.md`): with
the line alone, the Qwen3 1.7B 1K cells and the protocol cells of the
2026-10-08 sitting had no valid run. The session anchor (the llama.cpp CPU
arm) keeps the line.

LiteRT-LM on the NPU. One model has a bundle: this repo's own export of Qwen3
0.6B for SM8850, run on this repo's own build of the runtime with
`use_hw_cache_update_for_npu` off — three disclosures every record of the row carries
(subsection "LiteRT-LM on the NPU" below). The other four models have no
SM8850 bundle, published or exported:
`exclude=no-sm8850-npu-bundle-published-or-exported`.

Cells, all Galaxy S26 only (the Pixel 8a has neither a Hexagon NPU nor an
Adreno GPU), each starting with the weekly session anchor (the llama.cpp CPU
arm on Qwen3 0.6B): `matrices/dashboard-npu-v1-android-s26.cells` (short-chat
and `long-context-1024-gen256` at `context-tokens=2048`, five models × npu /
gpu, the weekly files' cooldowns), `matrices/dashboard-npu-protocol1024-v1-android-s26.cells`
(`native-benchmark-1024x256`, five models × npu / gpu) and
`matrices/dashboard-npu-litert-v1-android-s26.cells` (the LiteRT-LM NPU row:
short-chat on Qwen3 0.6B; its 1K row and the other models' rows excluded). The
weekly job measures the short-chat rows only, since 2026-10-09 ("NPU and Android
GPU rows in the weekly set" below); the 1K rows, the protocol file and the
LiteRT-LM NPU row stay by-hand.

### LiteRT-LM on the NPU (arm `litert-lm-npu`, runner wired 2026-10-08)

Bundle. `model_qualcomm_SM8850.litertlm`, 783,864,161 bytes, sha256
`f8909326639011c6123126c06c4f7d205857b1915c8b49de6844522fe5d211f2`,
side-loaded by local path: litert-torch's `npu_export` pipeline of 2026-08-21
on `Qwen/Qwen3-0.6B` — stages 1–3 on the Mac (export with int8 weights,
`dynamic_wi8_afp32`; calibration on 3 prompts × 8 decode steps; static-range
quantization with 16-bit activations), stage 4 compiled ahead of time for
SM8850 in a Linux container (that compile's own log is not kept). Prefill signature 128 and a KV cache
of 1,024 tokens, both fixed at export. Its metadata section is that day's
static-range build's byte for byte; the same day's re-calibrated build (10
prompts × 32 steps) is another file and not this row's. The quantizer's log
also says "Forcing a16w4 per-tensor for Hadamard rotation FC ops"; whether
this graph has such ops is unverified. No SM8850 bundle of these models is
published. `model.quantization` names the export by its sha256
(`android/bench/run_cell.py` `OWN_NPU_BUNDLES`: `npu_export` names every
output `model_qualcomm_<SoC>.litertlm`, whatever the model and recipe, so the
name says nothing); `conditions.contextTokens` is `aot-fixed-1024` (no
`--max_num_tokens`: the bundle's cache is fixed). A file the table does not
know keeps quantization `unrecorded` and `aot-fixed (cache length unrecorded)`.

Runtime. A source build of `litert_lm_advanced_main` from a shallow clone of
LiteRT-LM `main` on 2026-08-21 JST (main at or before `b12c62c7`: it carries
`e3feda9e`, not `90f42140`), 39,908,888 bytes, md5
`ca629242e622c3547a64ac6629f104cb`, with the Qualcomm dispatch library from
the same build (its LiteRT revision is not recorded), the QNN libraries of
QAIRT 2.47.0.260601 and the V81 skel beside it. The official v0.16.1 Android
binary could not be paired with a dispatch library (the LiteRT v2.2.0 release
`.so` fails its runtime-version check; 2026-09-08). On the phone the build sits
flat in `/data/local/tmp/llmbench/engines/main-20260821-selfbuilt/` (the skel
in `dsp/`; `android/README.md`, "Side builds"), and cells name it
`engine-build=main-20260821-selfbuilt`. The witness reads the tool and six
libs (`libLiteRtDispatch_Qualcomm.so`, `libGemmaModelConstraintProvider.so`,
`libQnnHtp.so`, `libQnnSystem.so`, `libQnnHtpV81Stub.so`,
`dsp/libQnnHtpV81Skel.so`) against `android/engine-pins.json` `litert-lm` →
`main-20260821-selfbuilt`. That entry is written from the phone's files on the
first device run (the binary has no host copy); until then the records stamp
`unknown (…)`, and a sitting stops such a cell before it launches. Records
carry `engineVersion` = that key, `engineArtifact` = the tool's sha256 and
`conditions.engineBuild`.

Command (`conditions.engineCommand`, whole):
`LD_LIBRARY_PATH=<build> ADSP_LIBRARY_PATH="<build>/dsp;/system/lib/rfsa/adsp;/vendor/lib/rfsa/adsp;/dsp"
<build>/litert_lm_advanced_main --backend=npu --model_path=<bundle>
--input_prompt_file=<prompt> --max_output_tokens=<budget> --async=false
--benchmark --benchmark_prefill_tokens=0 --benchmark_decode_tokens=0
--use_hw_cache_update_for_npu=false --litert_dispatch_lib_dir=<build>`.
`--benchmark` with no synthetic token counts keeps the real prompt and prints
BenchmarkInfo; without it this binary prints no rate (LiteRT-LM `main`
`runtime/engine/litert_lm_lib.cc`: the reply is printed whenever
`benchmark_prefill_tokens` is 0, BenchmarkInfo only under `--benchmark`).
`use_hw_cache_update_for_npu` is off: with it on, this bundle's output is broken on
the S26 (google-ai-edge/litert-torch#1290). `conditions.hwCacheUpdateForNpu`
is the engine's own echo of that setting. The other NPU switches keep their
defaults.

Registration lines. `conditions.backendRegistered` carries the engine's own
lines: `Choose backend: npu`; the settings echo (`executor_settings: backend:
NPU`, `use_hw_cache_update_for_npu`, `litert_dispatch_lib_dir`); the NPU
accelerator's registration (`RegisterAccelerator: … name=NpuAccelerator`,
`NPU accelerator registered.`); the dispatch library loaded; QNN's
`BackendType`; each subgraph the dispatch delegate took (`Replacing … with
delegate (DispatchDelegate) …`); the QNN contexts created; addresses read as
`<addr>`. A launch counts as the arm's when it chose the npu backend,
registered the NPU and the dispatch delegate took at least one subgraph — a
bundle with nothing compiled for this NPU registers it and runs on XNNPACK.
Anything less is flagged `backend-not-registered`: kept in raw, a failed
launch (`FAILURES.txt`), pooled into no number. LiteRT logs "NPU accelerator
could not be loaded and registered" for each environment after the first, on
healthy runs too, so that warning is not read.

Text check. The reply — after the engine's "Running single-turn conversation"
line, up to BenchmarkInfo, the engine's log lines taken out, from `[thought]`
on when the reply has a thinking channel — goes through the same text check as
the 1K rows (text-check-rule). The LiteRT-LM CPU and GPU short-chat rows stay
unchecked, as before.

Memory and cache build. Memory is the host process's VmRSS / VmHWM; the NPU's
buffers are outside them, and `rssBasis` says so. The first launch per device
and bundle is labelled `firstEver` by LiteRT-LM's marker, as on the CPU and
GPU; whether an AOT bundle builds anything on its first launch is for the
first device run to show.

Tasks. The bundle's own cache only: the runner and `scripts/validate_cells.py`
refuse `context-tokens=` and `endurance-*` on this arm. Short-chat on Qwen3
0.6B is the prompt row; its 1K text task is `exclude=aot-cache-length-1024`
(the prompt alone is 1,339 tokens on LiteRT-LM's Qwen3 0.6B, against a
1,024-token cache). `native-benchmark-*` runs since 2026-11-09, on a bundle
and a build of its own (below).

#### Forced counts on the NPU (`native-benchmark-1024x256`, 2026-11-09)

`matrices/native-benchmark-1024x256-litert-npu-v1-android-s26.cells`, one row:
Qwen3 0.6B, prefill exactly 1,024 token ids in one prefill call, decode
exactly 256 tokens that EOS cannot stop — the task the other runtimes run in
`matrices/native-benchmark-1024x256-v1.cells`.

Bundle. `Qwen3-0.6B_qualcomm_sm8850_p1024_ekv2048_chatcal.litertlm`, 810,650,799
bytes, sha256 `868a11d5cf85629305a8e310e5acbd1bf8024d7a8c963770e97cfbf442cca246`, side-loaded by local path: litert-torch's
`npu_export` at commit 6d4c622 on `Qwen/Qwen3-0.6B` (revision c1899de2) with
one change, the prefill attention mask broadcast over the query heads instead
of concatenated per head (hf-to-litertlm
`mnn_pocket_work/npu/litert_torch_6d4c622_split_cache_mask.diff`: at this size
the concatenated int16 mask would be 12,582,912 bytes, past the 1 MiB at which
the HTP's ADD mis-pairs rows, google-ai-edge/litert-torch#1184); int8 weights
(`dynamic_wi8_afp32`), calibration on 25 items rendered with the model's own
chat template and passed unformatted (`npu_export`'s first 10 bundled sample
prompts with thinking on, 10 short questions whose thought is written to its
end, 2 two-turn chats, 3 prompts with thinking off; up to 32 decode steps after
each: with the published metadata's template the stage's own formatting
falls back to Gemma turn markers for this model, and a bundle calibrated on
those broke the token after `<think>` and `</think>` on the S26), the rotary
position range widened to the whole cache
(2,047.9375, an int16 scale of 1/16) before the static-range quantization with
16-bit activations; stage 4 compiled ahead of time for SM8850 with QAIRT
2.47.0.260601 (the aux graphs left to the CPU; weight sharing on, the
compiler's default: one context binary of 648,052,736 bytes). One prefill
signature, `prefill_1024`, and a KV cache of 2,048 tokens, both fixed at
export; read back from the bundle: `prefill_1024` takes embeddings
[1, 1024, 1024] and `decode` [1, 1, 1024], each a single `DISPATCH_OP`, and
each of the 56 KV inputs is [1, 8, 128, 2048] (K) or [1, 8, 2048, 128] (V),
int16 (in `prefill_1024` the last layer's two are float32). Its
metadata section is `litert-community/Qwen3-0.6B`'s (the published CPU file's
template, stop token and model type) with `max_num_tokens` 2,048.
`OWN_NPU_BUNDLES` names it: `conditions.contextTokens` `aot-fixed-2048`.

The file was written again on 23 December 2026: sha256
`89b441f8526cae115a3df25929ccb29bd290229160554e116ff5347411adc7f0`, the same
size. Its five sections are the same bytes as those of the measured file; the
header holds another time and id, so the sha256 of the whole file differs.
The numbers stored before 25 December 2026 were measured with the first file, which
is no longer kept. The runs of 25 December 2026 used the file written again.
The sha256 of each section, as `python3 scripts/measured_files.py sections
<file>` prints it:

| Section | Bytes | sha256 |
| --- | --- | --- |
| `tf_lite_prefill_decode` | 648,091,408 | `cdc687a6dd87a0f3df8567c60627cc4445564d67f146fb0537932523d85cff3d` |
| `tf_lite_embedder` | 159,232,944 | `70f5fbc69d7fff80ea09114585918221c72e00596197aee6c377fee7aacf5159` |
| `tf_lite_aux` | 1,144,256 | `ae39a9bf5faf94a117bf5e0b9e775368d122c2be8e41a306b81711a6ff7ccc4f` |
| tokenizer (`kind 6`) | 2,142,149 | `f8c60e814140eff4ea766b3de0354f1236ac945273984a40b6a51bff3f2b8050` |
| metadata (`kind 5`) | 3,247 | `59575d580fc87630c9083fbcc249c9f1729ec4da82841db9f1c177ad4ec4a523` |

The tools take both files for one model (`scripts/measured_files.py`
`SAME_SECTIONS`).

Runtime. `engine-build=v0.19.1-qnn247`: LiteRT-LM v0.19.1's
`litert_lm_advanced_main` built from the tag with its own Qualcomm dispatch
library, the two libraries the tool needs and QAIRT 2.47.0.260601's QNN
libraries, the V81 skel in `dsp/` (`android/engine-pins.json`,
`android/README.md` "Side builds"). The bundle's context binaries are QAIRT
2.47's, the libraries' too: the engine logs "Context binary SDK version
matches current SDK" (kept in `backendRegistered`).

Command (`conditions.engineCommand`, whole):
`LD_LIBRARY_PATH=<build> ADSP_LIBRARY_PATH="<build>/dsp;/system/lib/rfsa/adsp;/vendor/lib/rfsa/adsp;/dsp"
<build>/litert_lm_advanced_main --backend=npu --model_path=<bundle>
--benchmark --benchmark_prefill_tokens=1024 --benchmark_decode_tokens=256
--async=false --use_hw_cache_update_for_npu=true --litert_dispatch_lib_dir=<build>`.
In benchmark mode the session takes the default prompt text's ids without a
template and resizes them to 1,024 (zeros after them), and while a benchmark
decode count is set the decode ignores stop tokens (LiteRT-LM v0.19.1
`runtime/core/session_utils.cc`, `runtime/core/session_advanced.cc`,
`runtime/core/tasks.cc` `ShouldStop`; the output cap defaults to none). The NPU
executor splits a prefill over the bundle's prefill signatures, so 1,024 ids
on a bundle whose only one is `prefill_1024` are one call.
`use_hw_cache_update_for_npu` keeps the build's default, on: LiteRT-LM's own code
updates the KV cache on the CPU, in place of the bundle's graph for it (the prompt
row's off is the 2026-08-21 build's); the other NPU switches keep theirs.

Counts. The engine's BenchmarkInfo is the check
(`parsers.litert_native_counts`): one prefill turn of 1,024 tokens and one
decode turn of 256; anything else is flagged (`prefill-turns-not-one`,
`prompt-token-count-mismatch`, `decode-token-count-mismatch`,
`native-count-line-missing`), the run is not an OK run, and no number counts it
(run-ended-rule, `methodology/fairness-rules.md` §14). Records carry the
counts in `conditions.nativeBenchmark`. There is no reply and no text check.
The first launch of the bundle on a phone is its `firstEver` cache build, so
the row asks for four runs.

## ONNX Runtime GenAI arm (v1, 2026-10-07)

`matrices/dashboard-ortgenai-v1.cells`: Qwen3 0.6B / 1.7B / 4B on the onnx-community GenAI folders
(`file=` the folder, `revision=` each repo's commit), short-chat and the 1K text task at
`context-tokens=2048`; arms `onnxruntime-genai-cpu` (Mac, Android) and `onnxruntime-genai-webgpu`
(Mac). Gemma 4 E2B / E4B rows are `exclude=` with their reason, the Pixel 8a's Qwen3-4B rows carry
the 4B-class `exclude-on=`, the iPhone rows are in the weekly set since 2026-10-09 (the pinned
build carries the adapter), and there is no anchor row (the weekly file is an owner decision). The regime is the platform's: on the
Mac one engine process per cell (run 1 cold, runs 2..N warm, the warm median headlines, as
`yardstick run --runs N`), on Android a fresh process per run (cold). Drivers, pins, recipe
labels, regime, timing, memory and telemetry: [docs/ortgenai-arm-v1.md](ortgenai-arm-v1.md).

## ONNX Runtime GenAI arm in the weekly set (2026-10-09)

Since 2026-10-09 the Mac block of `dashboard-text-v1.cells` ends with the 12 Qwen3
rows of `matrices/dashboard-ortgenai-v1.cells` (0.6B / 1.7B / 4B, short-chat and the 1K text
task at `context-tokens=2048`, the CPU EP and the WebGPU plugin EP, the engine default; one
engine process per cell, run 1 cold, runs 2-4 warm). The Galaxy S26 measures only the two
Qwen3 short-chat cells (0.6B, 1.7B), from `matrices/dashboard-ortgenai-v1-android-ort.cells`
in [the schedule](../ops/dashboard-v1/schedule.json). On 8 October 2026 the Galaxy S26 ran the 1K cells and the 4B cell
with ONNX Runtime 1.30.0. The CPU clock fell more than 15 % in every launch, so those cells stayed out of the weekly set.
Android now uses 1.32.0, which includes the fix for slow prompts introduced in 1.31.0 (microsoft/onnxruntime#33196).

In the regular schedule the Galaxy S26, Pixel 8a and Pixel 11 Pro run these two rows in the Qwen3 parts of the set
(`in_parts`), taking turns with the other engines. In the temporary schedule (`for_now`) only the Galaxy S26 and
Pixel 11 Pro run the separate `-ort` session. Its first row is the llama.cpp Qwen3 0.6B short chat used to check the session.
The Mac sitting grows by about 35 minutes (the
2026-10-08 sitting: 34 minutes for the 12 cells and their anchors; `expected_hours` 3.2 → 3.8),
the S26 sitting by about 15 minutes (`expected_hours` 7.9 → 8.2).

The iPhone rows are in the weekly set since 2026-10-09 too: the iPhone section of
`dashboard-text-v1.cells` ends with the six Qwen3 rows of the same file (CPU EP, the release
XCFramework 0.17.0 through the app's adapter, the engine default; one app launch per cell, run 1
cold, runs 2-4 warm), and `dashboard-longctx1024-v1.cells` carries their three 1K twins. The night
job installs nothing, so they waited for the iPhone 18 Pro's pinned app build to carry the adapter:
that build was rebuilt from main on 2026-10-09 (its provenance: `docs/dashboard-recurring-job-v1.md`
§3). The iPhone 18 Pro sitting grows by about one hour (the 2026-10-08 by-hand sitting: three
holds, 59.5 minutes, for the six cells with each model's first fetch, four gate retakes and one
pair of anchors; `expected_hours` 4.8 → 5.8, `timeout_hours` 8 → 9). Both iPhones read the same file: an app built before the adapter
(2026-10-08) ends these launches at "unknown runtime" with no record — a SHORT cell, not retried,
after its cooldown.

## NPU and Android GPU rows in the weekly set (2026-10-09)

Since 2026-10-09 the Galaxy S26's weekly sitting ends with the short-chat rows of
`matrices/dashboard-npu-v1-android-s26.cells`: `matrices/dashboard-npu-v1-android-s26-short.cells`
holds the session anchor and those ten rows (five models × `llama.cpp-npu` / `llama.cpp-gpu`, the
Snapdragon build of the pinned release), byte-identical to the plan file, which stays the file the rows
come from and the dashboard page reads. It runs through `devices.s26.extra_cells` in
`ops/dashboard-v1/schedule.json` as its own session (`-npu`) after the ONNX Runtime one, and only
while that build is on the phone (`/data/local/tmp/llmbench/engines/<engine-build>`,
`android/README.md` "Side builds"); without it the job skips the session and runs the rest of the
sitting (`docs/dashboard-recurring-job-v1.md` §3, "Per-device extra files").

Why short-chat only. On the 2026-10-08 sitting a short-chat launch of these arms raised the
battery −0.1 to +1.6 °C, a 1K launch of Qwen3 4B or Gemma 4 E2B +0.4 to +4.1 °C, and a llama-bench
1024/256 launch of Qwen3 1.7B +4.7 / +6.4 °C (NPU / GPU); at 120 s cooldowns one llama-bench
launch of Qwen3 1.7B took the battery from 34.0 to 40.4 °C, and four 1K launches of Qwen3 4B from
32.5 to 38.9 °C. The job has no battery-temperature stop (the runner waits up to 600 s for thermal
status 0 before a launch, then runs), so those cells stay by-hand sittings with their own cooling.

Time, from the records of that sitting (the job runs the default campaign mode: the anchor's three
runs first, 120 s apart, then three rounds over the ten cells, each launch after its row's
cooldown — 120 s for Qwen3 0.6B / 1.7B, 300 s for Gemma 4 E2B, Qwen3 4B, Gemma 4 E4B). Cooldowns:
2 × 120 + 3 × (4 × 120 + 6 × 300) = 7,080 s. Launches: the wall time from one record to the next
less the cooldown (the launch and the runner's work around it), median per cell, NPU / GPU —
Qwen3 0.6B 6 / 9 s, 1.7B 9 / 14, Gemma 4 E2B 14 / 18, Qwen3 4B 17 / 22, Gemma 4 E4B 21 / 26; the
anchor 4 — 156 s a round, 480 s in all. About 126 minutes, 2.1 h (2.2 with one gate retry: 180 s,
then the cell's three runs 120 s apart); no model push (the storage halves have just pushed the
five files). `expected_hours` 8.2 → 10.3 for the S26, the session's own `timeout_hours` 4
(1.5 × 2.1, rounded up); a sitting that starts at 02:00 ends about 12:20.

Storage: `min_free_gb` 7 is the room to push back the GGUF files a rotation between the halves can
take away (Qwen3 1.7B, Gemma 4 E2B, Qwen3 4B: 6.6 GB as the job counts space, KiB / 10⁶, from the
phone's `models/` listing of 2026-10-08), not the session's 11.8 GB footprint (the five files): a
floor above what the halves leave free (13.9 GB after them on 2026-10-05) would rotate their
LiteRT bundles and caches out every week (job doc §3).

Expected each week, from the job's code path (not yet seen in a weekly session): the GPU's first
Qwen3 4B and Gemma 4 E4B launch is labelled `firstEver` and pools into no number (n 2 of 3). The
rotation before a part deletes the other parts' copies with their markers, the parts push those
files again, and a re-push drops the file's markers too (`run_cell.push_verified`); the GPU marker
is per model, while the OpenCL program cache it stands for is per build (`engines/<tag>/clcache`,
which the rotation leaves alone). A marker per build is the open fix.

## ExecuTorch in the weekly set

Mac parts `a` and `b` run local Qwen3 exports on XNNPACK and the MLX delegate.
Each size, task and backend has one row, on the pinned release.
The MLX rows run Qwen3 exports with the settings of ExecuTorch's LFM2 recipe: BF16, groups of 64 and the token table on the GPU.
The [trial of 27 December](../results/trials/2026-12-27-executorch-lfm2-recipe-m4max-gpu/README.md) compares them with the files before on 0.6B and 1.7B.
The Gemma 4 rows record why they cannot run. XNNPACK lacks a warm regime and
the exporter has no MLX path. See [the ExecuTorch guide](executorch-arm-v1.md).
The Android rows have been in the weekly set since 2026-12-20. They run in the parts for each model
in the regular schedule and as a separate list under `for_now`. The iPhone rows need the ExecuTorch build of the app, which replaces the Core AI build
under the same bundle id, so they are by-hand sittings only.

## Protocol cells: the headline regime (2026-10-08)

A `native-benchmark-<P>x<D>` cell is one launch of an engine's own benchmark entry: its first
call cold, the calls after it warm (LiteRT-LM's passes 2..N of a `--runs N` launch;
the Core AI stock arm's trials 1..N, the ones `llm-benchmark` averages; llama-bench's in-process
repeats, all recorded warm). On Android a llama-bench run is two such launches, one for the
prefill test and one for the decode test ("llama.cpp protocol rows: two launches per run",
below). Since 2026-10-08 a protocol cell headlines the protocol's regime
(`methodology/protocol-gemma4.md`: warm for the side-by-side, cold reported separately as
first use) on every platform and for every arm: the warm median wherever the session has warm
runs, with the session's cold first-call median beside it (`cold_tps`), and the cold median only
where the session has none — the LiteRT-LM protocol sittings before 2026-10-08 made one call per
launch. The text tasks keep their platform's regime (warm on the Apple lanes, cold on Android), except that an
Android cell whose records name the second pass of their launch as the one that counts (`conditions.countedPass`)
reads it, `(warm)`, with the first pass beside it (`cold_tps`, `cold_prefill_tps`,
`cold_ttft_ms`). `start_to_first_word_ms` is the wall clock from the start of the program to the first word of the
first pass. Where no second pass is valid the cell has no number and says so.
A later set of runs of the same release whose launches make one pass (an anchor row may) never takes the place of one that counts the
second. The first set of runs of a new release has its number, and its `pass_state` says what it is.
One rule for this repo's dashboard table and the dashboard page: `scripts/render_dashboard.py`
`headline_regime` (its detail table gives the cold value; a grid cell that reads another regime
than its device's header says `(cold)` / `(warm)`; one whose launches' fifth pass was still more than 5 % faster than the
middle of passes 2 to 4, `still_rising`, says `↗` and is never called the slower one in it), followed by the dashboard page.
Before this, the bench table read protocol cells by the platform's regime (an Apple cell with
cold runs only showed no number, an Android llama-bench cell likewise) and the dashboard page by
"cold where the cold pool has runs".

## Artificial Analysis set on the iPhone 17 Pro (2026-10-15)

`matrices/dashboard-aa-v1-ios.cells` measures the 23 models of Artificial Analysis's mobile benchmark
that have a `.litertlm` in litert-community, on the iPhone 17 Pro: the phone Artificial Analysis
measures on, so the rows sit on the same hardware as its published llama.cpp numbers (its own
numbers, never pooled with these). Engine = LiteRT-LM v0.18.0 on the Metal GPU, in a separate build
of the app (bundle id `com.daisukemajima.llmbench`) beside the phone's other bench builds; regime =
the protocol row (`native-benchmark-1024x256`, prefill 1024, decode 256, context 2048, four
`benchmark()` calls in one launch, call 1 cold), each preceded by a two-run `short-chat` row of the
same model: the task record the native importer needs (`--like`) and the reply text of that bundle
on this engine. One file per repo, named by `ModelCatalog.liteRTLM` (the int4 file where the repo
has one); the two gated repos (Gemma 3 270M, Llama 3.2 3B), whose terms have to be accepted on the model page first, are side-loaded, since the app holds no
Hub token. The set runs as nine slot files (`dashboard-aa-v1-ios-i1` … `-i9`, each estimated under 45 minutes,
Gemma 4 E2B and E4B first) through `scripts/dashboard_job.py iphone17pro --cells <slot>`, with the
models fetched beforehand; Gemma 4 12B (a 6.88 GB file) is run, and a load that does not fit the
app's memory stays as that cell's record.

## llama.cpp on b11721 (2026-10-19)

The llama.cpp pin moved from b8999 to b11721 on every platform (2026-10-19: the
comparison arms are measured on their current release too; `environment.lock.json` `arms.llama.cpp`,
`android/engine-pins.json`). The re-measure runs from three cells files, each holding its platform's
session anchor row and the weekly set's ten llama.cpp rows (short-chat and the 1K text task of the five
models), byte-identical to their sources: `matrices/dashboard-llama-b11721-mac.cells` and
`-ios.cells` (`matrices/dashboard-text-v1.cells`), `-android.cells` (the a / b1 / b2 halves; its first row
is the Android session anchor, a llama.cpp row, and the Pixel 8a skips the 4B-class rows by their
exclude-on, as in the weekly set). Each runs as one job-route sitting per device
(`docs/dashboard-recurring-job-v1.md` section 2). The Apple builds stamp the xcframework's tag sidecar;
on Android, where b11721's CPU tools are the same 7 KB launchers as b10903's, the witness also matches
the libraries the pin lists (`so_files`) in the flat directory, and a phone holding another build's
libraries stamps `unknown`.

## Qwen3 0.6B LiteRT-LM file (2026-10-19)

Since 2026-10-19 the page's Qwen3 0.6B LiteRT-LM rows (short-chat, `long-context-1024-gen256` and
`native-benchmark-1024x256`, CPU and GPU, every platform) run `Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm`
from litert-community/Qwen3-0.6B: dynamic INT4 weights in blocks of 32, FP32 activations, the GPU-graph
build (Hub blob sha256 `03e7da1e…2856`, 344,671,744 B, hashed from the bytes in the Mac's Hub cache).
Until then they ran `qwen3_0_6b_mixed_int4.litertlm` (sha256 `7900eb4e…22c1`). That file's embedded chat
template predates LiteRT-LM 0.18, and on v0.18.0 the engine drops the user turn: its own log reads
`Prefill Turn 1: Processed 9 tokens` whatever the prompt (seven S26 anchor phases, three launches each, the last
`2026-10-19-dashboard-v1-s26-0180-protocol8-anchor-android`), the same mechanism as
google-ai-edge/LiteRT-LM#3688. The 2026-10-15 exclusion of that file's Android
chat rows (`exclude-on=pixel8a,s26:hub-bundle-chat-template-predates-litert-lm-018-prompt-dropped-issue-3688`,
0ee7a28f) is resolved by the new file: the moved rows no longer carry it.

Two candidates were probed on the Galaxy S26, GPU short-chat, one launch each (2026-10-19 05:10 and
05:13 JST, `results/raw/2026-10-19-probe-q06-s26-android-android/`): a check that the prompt arrives,
not a session.

| File | `Prefill Turn 1` | decode tok/s | prefill tok/s (that line) | peak resident MB |
|---|---|---|---|---|
| `Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm` | 19 tokens in 98.4 ms | 76.5 | 193 | 861 |
| `Qwen3-0.6B.litertlm` (dynamic INT8) | 19 tokens in 181.8 ms | 25.7 | 104 | 753 |

The rows took the wi4b32 file: it keeps them at INT4 and is the family of the Qwen3 1.7B GPU row's
`Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm`.

- Android (Galaxy S26, Pixel 8a, the DDP lab units): only `file=` changed. The model id stays
  `litert-community/Qwen3-0.6B`, since the runner fetches `hf_hub_download(model_id, file)` and the id
  is the Hub repo; the quantization label is `android/bench/run_cell.py` `ANDROID_QUANT_LABELS`'s "INT4
  (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-graph build 2026-08-04)". Rows in `dashboard-text-v1.cells`,
  `dashboard-text-v1-android-a.cells`, `dashboard-longctx1024-v1-android-a.cells`,
  `dashboard-protocol1024-v1-android.cells` and `dashboard-ddp-v1-android-s26.cells`.
- The Android LiteRT-LM session anchor moved with them (`anchors.cells` and the `anchor=1` rows of the
  1K and protocol files). A page cell and its series select rows by device, arm, model id, task and
  context, not by file (`scripts/render_dashboard.py` `build`, the dashboard page's build), so an anchor
  on the old file would put that file's number into the GPU short-chat page cell whenever an anchors
  phase is newer than that cell's payload, and the series would alternate between two files. The
  LiteRT-LM anchor does not gate admission: `dashboard_job.anchor_cells` sorts the non-litert arm first
  and `admit()` judges that one only. A regression pair across 2026-10-19 that is normalized through the
  Android LiteRT-LM anchor (a llama.cpp bump on Android) compares two files.
- DDP: the four rows now run on m1q-36 too, so the weekly DDP slot grows from 16 jobs in 2 sessions to
  20 jobs in 3 (at most 8 jobs a session). The two GPU rows give page numbers; the two CPU rows give
  none, as the lab units hold their CPU clock ceilings below the cpu-cap-rule line (the file's header).
- Mac and iPhone: the rows name a catalog id, not a file. The catalog already had
  `litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32` for this file (`ModelCatalog.swift`; label "INT4
  (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-graph build 2026-08-04)", the Android label's string; the Mac
  long-context ladder's id since 2026-09-18), and the 12 page rows moved to it:
  `dashboard-text-v1.cells` 4, `dashboard-longctx1024-v1.cells` 2, `dashboard-protocol1024-v1.cells` 2,
  `dashboard-coreai-v1-mac.cells` 2, `dashboard-coreai-v1-ios.cells` 2. The catalog is unchanged, so
  neither the app nor the yardstick needs a rebuild. The Mac and iPhone LiteRT-LM anchors keep
  `litert-community/Qwen3-0.6B` (the mixed INT4 file), a key apart from the page rows. A page cell under
  the new id stays empty until that id's first session: the old id's sessions belong to another key.
  Both ids share hfRepoId `litert-community/Qwen3-0.6B`, so the app looks for either file in
  `Documents/models/litert-lm/litert-community__Qwen3-0.6B/` and downloads nothing while that directory
  holds a file (`HFDownloader.snapshot`): on a phone that ran the old file, put
  `Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm` there before the first sitting.
- Text: the Android runner checks the decoded text of the 1K rows, not of short-chat (`run_cell.py`,
  text-check-rule). This file's text failed on the S26 GPU at the 2K prefill
  (`exclude=s26-gpu-garbage-text-at-2k-prefill` in `dashboard-longctx-v1-android-s26.cells`, v0.16.0),
  and its 1.7B sibling at the 1K prefill (open question 8); a 1K GPU row that fails the same way shows as
  text-fail, not as a rate. The probe read the prompt-token count only.
- Unchanged: the Mac and iPhone LiteRT-LM anchors (above), the dated one-off files (`dashboard-0180-*`,
  `catalog-*`), the 2K ladders (their measured 0.6B rows already ran the wi4b32 file; their mixed INT4
  rows are `exclude=` rows for its 2,048-entry KV), `release-regression-litert.cells` (its baseline
  campaigns ran the old file), `android-first-session.cells`, `apple-warm-matrix.cells`,
  `endurance-mac.cells` and the examples.

The re-measurement takes the release-triggered pass's route (`docs/dashboard-recurring-job-v1.md`
section 2): `matrices/dashboard-q06-dynamic-android.cells` (Galaxy S26, Pixel 8a) and
`matrices/dashboard-q06-dynamic-ios.cells` (iPhone), each the session anchor row and the moved rows
byte for byte; the next Mac sitting with these files measures the new id. If litert-community publishes
a re-export of the mixed INT4 file, one v0.18.0 launch's `Prefill Turn 1` line shows whether the user
turn arrives; moving back is the same edit in reverse and a re-measurement.

### iOS from 2026-10-19 12:2x: the INT8 bundle on the GPU, the INT4 bundle on the CPU

On the iPhone 18 Pro the dynamic INT4 bundle fails at engine creation on the Metal GPU under LiteRT-LM v0.18.0
(`Failed to create engine … Failed to modify graph with delegate`, 4 of 4 launches in three tasks,
`results/raw/2026-10-19-dashboard-v1-iphone18pro-q06-dynamic-ios/`; the same bytes load on the Mac's Metal GPU and on
Android's OpenCL GPU the same day). With
the mixed-INT4 bundle dropping the user turn on 0.18.0 (#3688), no INT4 Qwen3 0.6B bundle runs on the iPhone's GPU. Smokes
of 12:22 (short-chat, 19 prompt tokens, one launch each): the repo's dynamic INT8 bundle `Qwen3-0.6B.litertlm`
(`dynamic_int8`, LlmMetadata for 0.18.0 since 2026-10-12) on the GPU 46.5 tok/s decode, 158 prefill, 1,515 MB peak; the
dynamic INT4 bundle on the CPU 88.3 tok/s decode, 64.5 prefill, 505 MB peak.

Rows from 2026-10-19 12:2x: every iOS LiteRT-LM row of the Qwen3 0.6B (the anchors, the weekly set, the 1K ladder, the
protocol cell, the Core AI file's reference rows) runs `dynamic_int8` on the GPU (the arm the page's LiteRT-LM column
shows; the recipe label says INT8), and the weekly set gains a `backend=cpu` pair on the dynamic INT4 bundle (arm
`litert-lm-cpu`, as Android shows its CPU arm) so the 4-bit class stays measurable on the phone. Neither row claims the
other's class: the quantization travels in the row (quant-per-arm-rule). The Mac and Android rows keep the INT4 bundle.
First values: `matrices/dashboard-q06-int8-ios.cells`, one sitting on 2026-10-19. Revert = the ios rows back to
`dynamic_wi4b32_afp32`, the cpu pair out.

**2026-12-01.** The weekly iOS GPU rows again use
`Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm`, the file replaced on Hugging Face on 2026-10-31.
In the 2026-12-01 iPhone 18 Pro sitting, LiteRT-LM v0.19.0 created the engine on the Metal GPU
and completed four short-chat runs and four `native-benchmark-1024x256` runs at context 2048.
The iPhone 17 Pro and iPhone 18 Pro panels share the same GPU definitions, including the 1K text
and native 1024×256 cells, which now use this INT4 file.
The native 1024×256 cell is outside the weekly parts and is filled by a sitting run by hand.
The GPU anchors keep dynamic INT8 so the anchor series stays comparable, and the CPU rows keep dynamic INT4.

## Qwen3 0.6B candidate (2026-10-19)

A file for the iPhone Metal failure above that is not on the Hub, measured beside the current file in one set of runs per device
(2026-10-19). Nothing is uploaded and no page row moves: the candidate's rows live in their own cells
files, under their own model id.

- The candidate = the dynamic INT4 file's 2026-08-05 revision (litert-community/Qwen3-0.6B at 8414150f,
  sha256 `e3e29010…76cf`, 344,437,808 B; the bundle's creation timestamp is 2026-08-04T21:11Z) with the current file's
  LlmMetadata (Hub a3c5d805: the same fields but for `jinja_prompt_template`, which is LiteRT-LM's content-parts Qwen3
  template), put in by a metadata-only re-pack with litert-lm-builder 0.18.0: ExecutorMetadata, the HF tokenizer and
  the TFLite graph are byte-identical to the 2026-08-05 file, the LlmMetadata section is byte-identical to the current
  file's, the header's format version is the 0.18.0 builder's 1.7.0 (both Hub files carry 1.6.0). File
  `Qwen3-0.6B_dynamic_wi4b32_afp32.r0805meta018.litertlm`, sha256 `e6bf25c0cf7e1a09d19fc6ad716072bb5b8ac96a0eca75075a69f7ce8c1a8f91`,
  344,437,808 B, kept outside every repo.
- The graphs: both have the signatures prefill_128 / prefill_1024 / decode, a 32,771-entry KV cache in 28 layers, a bool
  mask and INT4 block-32 FC weights, so the current LlmMetadata (max_num_tokens 4096) fits the old graph unchanged. The
  2026-08-05 graph has no `odml.swiglu` composite (the current one has 28 per signature) and its prefill signatures output
  no logits; both carry `odml.rope`, `odml.rms_norm`, `odml.runtime_bmm` and `odml.cache_update`.
- Apple: catalog id `litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32_r0805meta018` (label "INT4 (dynamic, block-32
  weights, activations FP32, FP16 on a GPU; 2026-08-05 graph, 0.18.0 metadata, not on the Hub)"), side-loaded into
  `Documents/models/litert-lm/litert-local__Qwen3-0.6B-r0805meta018/`. Its hfRepoId is a litert-local one, not the Hub
  repo: `HFDownloader.snapshot` returns `Documents/models/litert-lm/litert-community__Qwen3-0.6B/` for every entry of the
  repo as soon as that directory holds a file, and `MediaPipeRuntime.locateModelFile` falls back to another `.litertlm`
  there when an entry's primaryFile is missing. On the Mac that directory is empty and the repo's entries read the hub
  cache (their records' `modelRevision`), so a candidate copied into it would move the Mac's 0.6B rows, the anchor
  included, onto the candidate, and the candidate's records would carry the hub cache's revision. Records of a
  side-loaded bundle carry no revision; the catalog comment and this section hold its sha256.
- Android: the candidate's rows name the Apple catalog's id as their model id and give `file=` as the host path (`local=1`);
  `android/bench/run_cell.py` pushes a host path as it is (sha256-verified, the record's `model.sha256`) and
  `ANDROID_QUANT_LABELS` holds the label above for the file's name. Its own model id keeps the candidate apart from the
  current file (`litert-community/Qwen3-0.6B` + `file=`): the leaderboard groups by runtime and model id, and the job's
  `cells_with_records` by arm, model id and task.
- Cells: `matrices/q06-candidate-ios.cells`, `matrices/q06-candidate-mac.cells`, `matrices/q06-candidate-android-gpu.cells`
  and `matrices/q06-candidate-android-cpu.cells`: each the platform's session anchor row of `dashboard-text-v1.cells`,
  then the current file and the candidate in pairs with the same options (GPU short-chat, 1K, native 1024x256; CPU
  short-chat, 1K), using the dashboard rows of the time. Android is split by backend to keep sessions short.
  The morning’s six test rows and anchor took 57 min on the S26.
  Each pair runs in one session. The Mac session runs the yardstick built with the entry
  (`DD_MAC=.build/dd-mac-q06cand`).
- Reading: the candidate counts as no slower only if, in the same set of runs, warm decode and prefill stay within
  −3 % of the current file on every device and backend, and both files pass the text check.
  On the iPhone GPU the first question is whether the engine builds at all.

## Qwen3 0.6B on LiteRT-LM main@b7c40ea81: a GPU-composite export, and YNNPACK on the CPU (2026-10-20)

The Galaxy S26 has separate CPU and GPU lists for the Qwen3 0.6B side builds. These rows stay off the page.

- The engine. PyPI litert-lm 0.18.1 (2026-10-19) ships one library per platform with the GPU accelerators linked in,
  built from a tree whose `version.bzl` says 0.18.1; no public commit carries that version (main's says 0.19.0 since
  93d74126, 2026-10-06), there was no v0.18.1 tag yet (its commit, bda624851, is of 2026-10-20 22:29 UTC, after these
  rows were set up; see the files below), and the newest prebuilt libraries on main are those of b7c40ea81
  (2026-10-13). So the rows run main@b7c40ea81: `litert_lm_main` and `litert_lm_advanced_main` built at that commit
  with the commit's seven prebuilt android_arm64 libraries (the GPU accelerators among them; LFS oids checked): the
  side build `main-b7c40ea81` in `android/engine-pins.json`, the GPU rows; records stamp `engineVersion`
  `main@b7c40ea81`. The CPU rows run the heads of 2026-10-20: the side build
  `head-lm2ef6baeb-rtd469ea48-xnn878f1d8c-ynn-cpuonly`, the two tools built at LiteRT-LM main 2ef6baeb with LiteRT main
  d469ea48, XNNPACK 878f1d8c and slinky 9b2ee975 (LiteRT d469ea48's own pins) by `--override_repository`,
  `--define=litert_enable_ynnpack=true`, and `--@litert//litert/build_common:build_include=cpu_only` (LiteRT d469ea48's
  GPU code needs ML Drift repositories that LiteRT-LM 2ef6baeb's workspace does not define; the CPU rows need no GPU);
  records stamp `engineVersion` with that tag. The pin stays v0.18.0.
- The files. The current Hub file `Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm` (lfs sha256 `03e7da1e…2856`) and E2, a
  local export of the same model with litert-torch 0a81bf6f's `--apply_gpu_composites=True` (its GPU flag set,
  dynamic_wi4b32_afp32, prefill 128 + 1024, the official Qwen3 LlmMetadata; sha256 `fbbf0657…5b79`, not on the Hub).
  v0.18.0's OpenCL kit builds no engine for E2 (`unexpected type name 'float4'`), so E2 has no v0.18.0 row; nor a
  v0.18.1 one: the v0.18.1 tag (bda624851) ships v0.18.0's prebuilt GPU and OpenCL accelerators byte for byte, and a
  kit of them with `litert_lm_advanced_main` built at the tag (its WORKSPACE patched so that it evaluates) fails E2
  the same way on the Galaxy S26 (2026-10-26, `results/raw/2026-10-26-t1b-qwen3-0181-s26-android/`, console logs only, no
  records). Model ids:
  the Hub file under `litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32` (the Mac catalog id of the same file), E2 under
  `litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32_gpucomposites_e2` (the candidate's form above), both with a host
  path in `file=` (pushed as they are, sha256-checked on the phone): the rows never share a cell with the page's
  v0.18.0 rows (`litert-community/Qwen3-0.6B` + `file=`), whose cells select by device, arm, model id, task and
  context, not by engine.
- Cells: `matrices/oct20-q06-gpu-a-android.cells` (the Hub file and E2 in pairs: the 1K task and the protocol, which
  launch `litert_lm_advanced_main` only), `matrices/oct20-q06-gpu-b-android.cells` (the same pairs on short-chat, which
  launches `litert_lm_main`) and `matrices/oct20-q06-cpu-android.cells` (the Hub file on the CPU: the protocol and the
  1K task, XNNPACK and `ynnpack=1` interleaved per round, one binary). The GPU side build's `litert_lm_advanced_main`
  is the one built at b7c40ea81 on 2026-10-14 (sha256 `ce1f25dc…5234`), the seven libraries the
  commit's prebuilt ones, byte for byte; its `litert_lm_main` (for part b) is built at the same commit. `ynnpack=1` is the arm `litert-lm-cpu-ynnpack` (android/README.md,
  "Side builds"): a toggle in the conditions only would pool the two into one cell.
- Reading: E2 against the Hub file only within one sitting on one build; YNNPACK on against off only within one
  sitting on one binary, with YNNPACK's own lines in every on launch and none in an off one.
- The control (the cells of 2026-10-21, the S26 sitting of 2026-10-22): `matrices/oct20-q06-cpu-ctl-android.cells`, six arms in one Galaxy S26 sitting, the
  protocol only. HEAD = the CPU rows' build and file, XNNPACK and `ynnpack=1` (the CPU file's two protocol rows as they
  are, so the sitting is also their S26 retake); slinky = the same build with slinky left at what LiteRT-LM 2ef6baeb's
  workspace resolves (side build `head-lm2ef6baeb-rtd469ea48-xnn878f1d8c-ynn-cpuonly-slinkytf`: slinky a3eec6fc of
  TensorFlow / XLA in place of LiteRT d469ea48's pin 9b2ee975, whose 26eddcb5 raises the Android spin count of the
  thread pool YNNPACK runs on from 1000 to 10000000); INT8 = the HEAD build on the Hub's dynamic INT8 file
  `Qwen3-0.6B.litertlm` (lfs sha256 `c5f39b41…`), whose FULLY_CONNECTED weights YNNPACK's delegate may take where it
  refuses the block-32 INT4 file's (the 2026-10-20 logs: 339 `dot.cc` `IsTensorSupported(weights, true)` lines per
  launch). Model ids: the slinky rows `litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32_ctl_slinkytf` (the same Hub
  file: a protocol capture is named by arm, model id and task only, so a second build of one cell in one session needs
  its own id), the INT8 rows `litert-community/Qwen3-0.6B/dynamic_int8` (the iOS and Mac catalog id of that file; its
  quant label is the catalog's string). Reading: YNNPACK on against off only within one build and file of that sitting.
- The context ladder (2026-10-23: XNNPACK and YNNPACK at 2K, 4K, 8K, 16K and
  32K context): E2 on the CPU rows' side build, the protocol (1,024 prefill and 256 decode tokens) at
  `context-tokens=` 2,048 / 4,096 / 8,192 / 16,384 / 32,768 (`--max_num_tokens`; E2's graph carries the export's
  32,771-entry placeholder, which the engine sizes to the flag at load: `magic_number=32771, target_number=<N>` in the
  console), XNNPACK and `ynnpack=1` of one binary at each allocation. Two sittings per phone:
  `matrices/ctx-ladder-q06-e2-ynnpack-a-android.cells` (2,048 / 4,096 / 8,192) and
  `matrices/ctx-ladder-q06-e2-ynnpack-b-android.cells` (2,048 again, the two sittings' tie, then 16,384 / 32,768, which
  run only through a memory gate: MemAvailable against the need extrapolated from sitting A, 10:00-18:00 JST; a row the
  gate does not pass carries its reason with the numbers, `exclude=` where neither phone passes and
  `exclude-on=<device>:` where one does not, so the table shows the reason). Model ids
  `litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32_gpucomposites_e2_ctx<N>`, one per allocation: a protocol capture
  is named by arm, model id and task only, and one id per allocation keeps E2's 2,048 rows of the CPU table apart.
  The Mac Studio's ladder, `matrices/ctx-ladder-q06-e2-ynnpack-mac.cells`: a sitting whose payload is the Mac session
  anchor, then, in the same Mac window, the five allocations on a macOS build of the side build's sources and flags,
  whose consoles `scripts/import_litert_cli.py` turns into records in the payload's `app-path-cli/` (a launch that
  other processes overlapped on its try and on its retake is kept as `.json.overlapped`, out of the summary).
  Reading: a ladder only within one sitting (devices drift between sittings), YNNPACK on against off only within one
  sitting, binary and allocation, with YNNPACK's own lines in every on launch and none in an off one.

## llama.cpp Gemma 4 rows before 2026-10-19 ran without the chat template (Mac and iPhone)

Every llama.cpp Gemma 4 row the Mac and the iPhones measured before 2026-10-19 (E2B and E4B; short-chat,
the 1K task and the Mac 2K ladder) is a bare-prompt run: the GGUFs' template is outside llama.cpp's
built-in set, and the adapter then sent the prompt without it (methodology/fairness-rules.md §1). Their
prompt-token counts show it: 12 for short-chat and 1,098 for `long-context-1024-gen256` (1,629 on the
2K ladder), where the LiteRT-LM Gemma 4 bundles read 20 and 1,106. On the Mac the text screen failed
only the E4B 1K replies, which continue the prompt's list as `1. [Item 1] 2. [Item 2] …` (text-fail on
the page); the E2B and short-chat replies passed it as continuations that happen to read like answers,
and are bare runs all the same. The iPhone rows carry no screen verdict: the 18 Pro's E4B 1K replies are
the same skeleton (`results/raw/2026-10-06-dashboard-longctx1024-v1-iphone18pro-c4-ios/`), and its page
number stands until the re-measure. Since 2026-10-19 the adapter renders the GGUF's own template
(Gemma 4 with `enable_thinking: false`, as LiteRT-LM and MLX answer) and every llama.cpp record carries
`conditions.chatTemplate` and `conditions.thinking`; the Qwen3 rows' prompt does not change (the
built-in chatml and the rendered template are the same text). The rebuilt yardstick (`.build/dd-mac-tmpl`)
and iPhone app re-measure the Gemma 4 rows with the rest of `matrices/dashboard-llama-b11721-mac.cells`
and `-ios.cells`, one job-route sitting per device; the page shows each cell's latest admitted session, so
that sitting replaces the bare rows. The Mac 2K ladder's llama.cpp Gemma 4 rows (`dashboard-longctx-v1.cells`)
are not in those files.

## Android llama.cpp Gemma 4 thinking (2026-10-19)

Every Android llama.cpp Gemma 4 prompt-task row before 2026-10-19 ran with thinking on, where every
other arm runs Gemma 4 off (methodology/fairness-rules.md §1, `budget-mode-rule`). `llama-cli … -st`
hands a template that can think `enable_thinking = true` unless told otherwise (b11721 and b11469 help:
`--reasoning` defaults to `auto`, "detect from template"), and the Gemma 4 GGUF template's own default
(off) never applied. On the S26, 30 short-chat and long-context runs of the b11469-snapdragon side build logged `[Start thinking]`. The short-chat budget can run out before an answer. The flat build’s raw records have neither a prompt-token count nor a reply. The summary gives prompt counts calculated later.
The run logs show the replies and the same thinking marker. Qwen3 thinks on every arm (the
template's default) and its rows do not change; llama-bench rows (`native-benchmark-1024x256`) have no
prompt and no chat template and do not change either.

The fix (`android/bench/run_cell.py`, `LLAMA_THINKING_OFF_FLAGS`): a Gemma 4 GGUF row — `gemma-4` in the
model id or file, any case — runs `llama-cli … -st --chat-template-kwargs '{"enable_thinking":false}'`,
on the flat build and on the side build, the template variable the Apple llama.cpp adapter passes. Every
llama.cpp prompt record now says which: `conditions.thinking` `false` (Gemma 4) or `"template-default"`
(the rest), and `conditions.chatMode` "single-turn, GGUF template, enable_thinking=false (-st
--chat-template-kwargs)" or, as before, "single-turn template default (-st)".

The S26 lists separate the two models and the two builds: `-s26-e2b` and `-s26-e4b` (llama.cpp, short chat and 1K), `-s26-side-e2b` and
`-s26-side-e4b` (`llama.cpp-npu` / `llama.cpp-gpu` short-chat), all `matrices/dashboard-llama-thinkoff-*.cells`
with the Android anchor row first. `matrices/dashboard-llama-thinkoff-ladder-android.cells` lists the
rest: the side build's E2B / E4B 1K rows (page cells, by hand as in the weekly set) and the S26's 2K
ladder (round mode). The page shows each cell's latest admitted session, so the first admitted sitting
after the fix gives these cells their new value; until then they show the thinking-on numbers.

## MLX Gemma 4 file (2026-10-19)

The page's MLX Gemma 4 rows (the Mac and iPhone short-chat and `long-context-1024-gen256` rows of
`matrices/dashboard-text-v1.cells` and the 1K rows of `dashboard-longctx1024-v1.cells`) run
`mlx-community/gemma-4-{e2b,e4b}-it-qat-OptiQ-4bit`; mlx-community also has
bundles with far more downloads, `gemma-4-{e2b,e4b}-it-4bit` and `gemma-4-{E2B,E4B}-it-qat-mobile`. The three
families were measured on the Mac in one session and the file follows the rule below. Download counts and
bytes are listed for the record; they are not read as speed.

Rule. The page's MLX Gemma 4 file is of the QAT class, the class of the page's comparison partner (the
LiteRT-LM Gemma 4 bundles, Google's wNa8o8 QAT mobile schema). Among the QAT bundles that the pinned
mlx-swift-lm loads and whose 1K replies pass the text check (text-check-rule; on the Mac, the session
checker's text screen), the page takes the one with the fastest warm decode on `long-context-1024-gen256` in
one sitting (`render_leaderboard.arm_row`'s warm median). Two within 5 % of each other go to the one with more
30-day downloads (the Hub API's `downloads`, read on the day of the sitting). A PTQ build is the page's second MLX
row, not a candidate for this one: its class is in the row's name (subsection "2 rows from 2026-10-19" below). A
bundle the pinned runtime cannot load stays in the table with its error.
(Until 2026-10-19 11:4x the rule read: "A PTQ build is measured for the table and is no candidate
(`ModelCatalog.swift`: the E2B PTQ build scored 78 % and the QAT build 87 % on GSM8K, n = 100).")

The bundles (Hub main and the 30-day downloads as read 2026-10-19 10:23 JST; bytes = every `*.safetensors` file
the yardstick downloads, each one's sha256 hashed from the bytes in the Mac's Hub cache and equal to the Hub's
`lfs.sha256`):

| Bundle (`mlx-community/…`) | Hub main | Quantization (the card; the config where the card says nothing) | Class | safetensors bytes | downloads, 30 days |
|---|---|---|---|---|---|
| `gemma-4-e2b-it-qat-OptiQ-4bit` | `6bf302fd` | QAT base `google/gemma-4-E2B-it-qat-q4_0-unquantized`; mlx-optiq per layer, 144 components at 8 bit and 132 at 4 bit, group 64, 5.24 bits per weight | QAT | 5,222,073,830 (weights 4,270,441,092, vision sidecar 951,632,738) | 956 |
| `gemma-4-e4b-it-qat-OptiQ-4bit` | `a78078f4` | QAT base `google/gemma-4-E4B-it-qat-q4_0-unquantized`; 221 components at 8 bit and 122 at 4 bit, group 64, 5.17 bits per weight | QAT | 7,478,790,516 (weights 6,522,439,186, vision sidecar 956,351,330) | 2,475 |
| `gemma-4-e2b-it-4bit` | `23876752` | `mlx_vlm.convert` of `google/gemma-4-E2B-it`, uniform 4 bit affine, group 64 | PTQ | 3,550,670,554 | 24,394 |
| `gemma-4-e4b-it-4bit` | `475b9088` | `mlx_vlm.convert` of `google/gemma-4-E4B-it`, uniform 4 bit affine, group 64 | PTQ | 5,146,800,534 | 31,114 |
| `gemma-4-E2B-it-qat-mobile` | `0548ff6d` | the card states none; config `quantization_config`, quant_method `gemma`: per-channel weights at 2 / 4 / 8 bit (MLP of layers 15–34 at 2 bit) with static input and output activation scales | QAT, mobile schema (by name and format) | 2,398,140,572 | 19,670 |
| `gemma-4-E4B-it-qat-mobile` | `65982052` | the same format (every MLP at 4 bit, lm_head and embeddings at 2 bit) | QAT, mobile schema (by name and format) | 3,455,955,670 | 15,219 |

The sitting: Mac Studio (M4 Max), 2026-10-19 10:41–11:08 JST, `results/raw/2026-10-19-mlx-gemma4-file-mac/`,
cells `matrices/mlx-gemma4-file-mac.cells` (the Mac session anchor row, then the four loadable bundles'
`long-context-1024-gen256` rows with the weekly rows' options, `cooldown=300 runs=4`; the qat-mobile rows are
`exclude=`), on the yardstick of the 2026-10-19 Mac weekly (`.build/dd-mac`, mlx-swift-lm `60bd0d78`).

| Bundle | warm decode tok/s (n, spread) | cold | prefill tok/s | peak footprint MB | text screen | the stored reply (its first 200 characters), read |
|---|---|---|---|---|---|---|
| E2B OptiQ (QAT) | 151.02 (3, 0.07 %) | 150.06 | 7,076 | 5,246 | PASS, 4 of 4 | lists the 25 items |
| E2B 4bit (PTQ) | 178.68 (3, 0.18 %) | 178.70 | 7,105 | 3,653 | PASS, 4 of 4 | declines: the passage is placeholder text |
| E2B qat-mobile | does not load | | | | | |
| E4B 4bit (PTQ) | 111.97 (3, 0.23 %) | 112.17 | 2,283 | 5,403 | PASS, 4 of 4 | declines |
| E4B OptiQ (QAT) | text-fail, no number | — | — | — | FAIL, 4 of 4 (reply-off-task) | declines |
| E4B qat-mobile | does not load | | | | | |

Prefill and peak are `arm_row`'s medians over the four runs (peak = `memoryPeakDuringDecodeMB`); a run that
fails the text check enters no column (text-check-rule).

- qat-mobile: mlx-swift-lm `60bd0d78` reads the `quantization` key of `config.json` only. These bundles carry
  `quantization_config` alone, so no layer is quantized before the weights are applied, and
  `Module.update(verify: .all)` rejects them: E2B `Unhandled keys ["input_activation_scale",
  "output_activation_scale", "weight_scale"]`, E4B `Mismatched parameter language_model.lm_head.weight … Actual
  [262144, 640], expected [262144, 2560]` (one launch each, `NOTES-qat-mobile-load.txt` in the campaign dir).
  The format matches the schema the LiteRT-LM Gemma 4 entry describes; whether it is the same checkpoint is
  unverified (the cards are empty).
- Text: the prompt asks for the list "using the passage above as context" after 18 lorem-ipsum blocks
  (`prompts/text/long-context-1024-gen256.txt`). The stored replies of three of the four bundles open by
  declining it (the records keep 200 characters of the 256-token reply); E2B OptiQ's starts the list.
  The screen is lexical (the session checker's `reply_rules` on each run's stored reply): the two 4bit replies
  name the subject while they decline and pass; E4B OptiQ's names none and fails, as in the 2026-10-19 Mac
  weekly. A hand-run dir gets no `text_screen.json` from the checker (the screen runs on job campaigns).
- E2B OptiQ read 151.02 here and 150.64 in the 2026-10-19 Mac weekly, on the same yardstick and the same
  weights: OptiQ's 2026-10-18 Hub revision moved the bf16 vision sidecar (`optiq_vision.safetensors`) to the
  repo root and registered it in the index; the text weights did not change (E2B: one blob, sha256
  `fd6e9b68…`, in the cached July, September and October revisions; E4B: the same two blobs in the September
  and October ones). The yardstick's `*.safetensors` pattern downloads the sidecar (about
  0.95 GB a bundle); the Gemma 4 loader drops its vision and audio keys. mlx-swift-lm does not read OptiQ's
  `kv_config.json` (per-layer KV precision).
- Host: two single-run dips kept their prefill (the anchor's warm run 450.80 beside 553.34; run 4 of E4B
  4bit's first launch at 92.27 beside 112.1). The gate quarantined that launch and its re-run is the row; the
  anchor row is GATE_FAIL (SPREAD 20.4, `FLAGGED.txt`), so cross-session comparisons of this dir do not go
  through it. `host_load.log` in the dir lists the busiest processes every 30 s (StorageManagementService at
  about one core throughout, a browser's renderers, WallpaperAerialsExtension); the cause of the dips is
  unverified.

Decision: the page keeps OptiQ for both models, measured and kept. It is the only QAT bundle that loads, so the
5 % and download steps did not come into play. The E2B rows keep their number; the E4B 1K cell keeps its
text-fail mark (the model declines the lorem passage, not an engine fault). No cells file changed for these rows.
The PTQ 4bit rows above are the speed of that class; since 2026-10-19 they are the page's second MLX row (below;
this paragraph first said "the rule keeps them off the page"). If a newer mlx-swift-lm loads
`quant_method: gemma` (`./bench release-watch` lists mlx-swift-lm drift), the qat-mobile rows of
`matrices/mlx-gemma4-file-mac.cells` lose their `exclude=` and run as candidates of the QAT class, in the
schema of the LiteRT-LM file. The iPhone leg is the same procedure in its own sitting.

### 2 rows from 2026-10-19

Decision (2026-10-19): the page's MLX Gemma 4 has two rows per model and platform, the
QAT OptiQ row the rule above picks and the PTQ row `mlx-community/gemma-4-{e2b,e4b}-it-4bit`, each with its class in
its name. Why:

- The page's llama.cpp Gemma 4 rows run a PTQ file too (unsloth `Q4_K_M`; Google's QAT GGUF does not load as shipped,
  `matrices/dashboard-text-v1.cells`, the note above the Android Gemma 4 E2B rows).
- The PTQ bundles are the ones people download: 24,394 (E2B) and 31,114 (E4B) downloads in 30 days, against OptiQ's
  956 and 2,475, about 25 and 13 times as many (the bundle table above, read 2026-10-19 10:23 JST).
- The speed a developer gets from MLX's most downloaded Gemma 4 builds is not left off the page; the class
  difference shows in the name instead of in a missing row.

Rows: in `matrices/dashboard-text-v1.cells` (short-chat and `long-context-1024-gen256`) and
`matrices/dashboard-longctx1024-v1.cells` (`long-context-1024-gen256`), every Mac and iPhone OptiQ row has the PTQ row
right after it, with the same options. The iPhone E4B PTQ rows carry no `exclude=` (the OptiQ E4B rows keep
`exclude=app-killed-at-model-load-sigkill`): their first sitting shows whether the phone loads 5.1 GB of weights.
Each Apple sitting gains four cells at `cooldown=300`.

Names (`scripts/bench_common.py` `LOGICAL_MODELS`, before the generic Gemma 4 patterns): `Gemma 4 E2B (QAT OptiQ)`,
`Gemma 4 E2B (PTQ 4bit)`, `Gemma 4 E4B (QAT OptiQ)`, `Gemma 4 E4B (PTQ 4bit)`. In the bench's table
(`scripts/render_dashboard.py`) they are the MLX rows' labels: two artifacts of one arm share a model row, so
`load_cells` gives both their full names, as for the CQ4 lineages; the LiteRT-LM and llama.cpp cells stay on the
`Gemma 4 E2B` / `Gemma 4 E4B` rows.

Undo: remove the PTQ rows from the two cells files. The names can stay; they label the PTQ ids only and keep the
E4B OptiQ build apart from the generic pattern, as the E2B one has been.

Numbers so far: the Mac's PTQ figures are the table above (one hand-run sitting,
`results/raw/2026-10-19-mlx-gemma4-file-mac/`). The page reads the weekly sittings, so its Mac PTQ cells read "not
measured" until the Mac's next weekly sitting runs the new rows. The iPhone 18 Pro's first PTQ sitting ran through
the job route with `matrices/mlx-gemma4-file-ios.cells` (the session anchor row, then the E2B OptiQ, E2B 4bit and
E4B 4bit rows of both tasks, byte-identical to the weekly rows) on 2026-10-19 13:15–14:15 JST, campaign
`results/raw/2026-10-19-dashboard-v1-iphone18pro-mlx-ptq-r3-ios/` (anchor phase `…-mlx-ptq-r3-anchor-ios/`; `-r3`:
the two earlier starts stopped before any payload cell). Every cell has its records: the E4B PTQ build loads on the
phone (peak footprint about 5.1 GB), so its iPhone rows carry no `exclude=`. The PTQ 1K replies decline the lorem
passage, as on the Mac. The two 4bit bundles were copied over USB from the Mac's Hub cache into the app's own Hub
cache first, so no cell downloaded over Wi-Fi: the app's MLX loader (swift-huggingface `HubClient`) reads
`Library/Caches/huggingface/hub/models--mlx-community--<repo>/refs/main` and `snapshots/<rev>/` in the app's container.
`devicectl device copy to` sends a snapshot directory's symlinks as links and refuses their `../../blobs/` targets
("File paths cannot contain '..'"), so each file goes in its own copy, the blob under the file's name.

## iPhone 17 Pro, Artificial Analysis slots: two models that do not run as chat (2026-10-19)

Slots `matrices/dashboard-aa-v1-ios-i*.cells`, LiteRT-LM v0.18.0 on the Metal GPU of the iPhone 17 Pro
(A19 Pro), bench app built from this repo at 93961ee6:

- `litert-community/gemma-3-270m-it` (`gemma3-270m-it-q8.litertlm`): the short-chat reply is empty. Each run
  decodes to the context limit (652 tokens after a 20-token prompt, `ctx=672`) and no visible text reaches the
  stream (time to first visible token 0, wall rate 0), 2 of 2 runs in both 2026-10-19 sittings of slot i5. The
  row's short-chat rate is therefore no chat rate (session checker `gen-budget`, text screen `reply-empty`);
  its native 1024/256 cell is a forced-length decode and reads no text.
- `litert-community/LFM2.5-1.2B-Instruct` (`LFM2.5-1.2B-Instruct_int4_gpu.litertlm`): the engine is not
  created, 2 of 2 launches: the Metal delegate's generated shader does not compile ("implicit conversions
  between vector types ('half4' ... and 'float4' ...) are not permitted"), DYNAMIC_UPDATE_SLICE then fails
  to prepare on the CPU, and the engine reports "Failed to modify graph with delegate". Its cells record the
  failure.
- 2026-10-20, slot i6 again (the same build): `LFM2.5-1.2B-Instruct` fails the same way in short chat (2 of 2),
  while the same file's native `benchmark()` runs on the GPU, 4 of 4 (1024 / 256 at context 2048: prefill
  2,275–2,298 tok/s after the cold launch's 1,372, decode 72.8–74.2 tok/s). The native import takes its record
  shape from a task record of the same model (`--like`), so that cell stays NATIVE_IMPORT_PENDING, without a record.
- `litert-community/MiniCPM5-1B` (`minicpm_wi4b32_wi8_afp32_gpu_opt.litertlm`, Hub revision d417eaa3): the native
  1024/256 cell cannot run with this file. The launch stops at its first run with "Input token ids are too long.
  Exceeding the maximum number of tokens allowed: 1024 >= 1024" (the cell asks for context 2048). Its short chat
  runs, at 24 prompt tokens where v0.16.0 read 20: the file's LlmMetadata for LiteRT-LM 0.18.0 (Hub commit
  d417eaa3, 2026-10-10, weights unchanged) ends the generation prompt with an empty think block
  (`<think>\n\n</think>\n\n`) when thinking is off, and v0.18.0 renders that template. The 4 extra tokens match it,
  and the reply is on topic (text screen PASS).

## 1K task tail (2026-10-19)

Decision (2026-10-19):
the cross-arm 1K task `long-context-1024-gen256` keeps its id, its 18 lorem blocks, its
budget (a prompt of about 1,024 tokens, decode 256, context 2048) and every cells row, and its tail
becomes the 2K ladder's `-noref` sentence on every arm at once. The protocol cell
(`native-benchmark-1024x256`: forced prefill, no prompt) does not change.

Why. The task is this repository's instrument for the arms with no forced-prefill entry point, and its old
tail asked the model to use the lorem blocks. With the model's own chat template applied, Gemma 4
declines them: llama.cpp b11721 E2B and E4B (1,106 prompt tokens) and MLX OptiQ E4B, 4bit E2B and
4bit E4B answer that the passage is placeholder text (`results/raw/2026-10-19-llama-template-probe-mac/`,
"MLX Gemma 4 file (2026-10-19)" above), so the column timed the decode of a refusal on some arms and
of a list on others. The `-noref` tail calls the blocks filler and asks for the same list from the
model's own knowledge; on the Galaxy S26 GPU both Gemma 4 bundles then filled the 256-token budget
(`results/raw/2026-10-12-catalog-x2-s26-android/`). The fix is the same for every arm.

| | tail (after the 18 blocks and a blank line) | `prompts/text/long-context-1024-gen256.txt` |
|---|---|---|
| until 2026-10-19 | "Using the passage above as context, list 25 distinct things on-device AI lets a phone do that a cloud model cannot. Number every item and give each one two full sentences of explanation. Do not stop early." | 5,219 bytes, sha256 `f64fb515…` |
| from 2026-10-19 | "The numbered blocks above are filler text and carry no information; do not summarize or evaluate them. From your own knowledge, list 25 distinct things on-device AI lets a phone do that a cloud model cannot. Number every item and give each one two full sentences of explanation. Do not stop early." (`LongContextTask.norefTail` = `NOREF_TAIL` in `scripts/gen_task_prompts.py`) | 5,311 bytes, sha256 `740112db…` |

The version mark. A text change under one id breaks the series, so every record says which text it
ran: `conditions.promptVersion` = `noref-2026-10-19` on the 1K records from the new text on, no key
on the records before. The Apple records get it from `BenchmarkTask.promptVersion` through
`RunConditions` (`BenchmarkRunner`); the Android runner, the DDP records and the Mac ONNX Runtime GenAI,
uzu and ExecuTorch drivers from `prompts/text/versions.tsv`, which the generator writes with the prompt
files. `long-context-2048-gen256-noref` is named `noref-2026-10-12`, its text since its first records:
its records before 2026-10-19 carry no version and the same text. `results/summary/device-runs.csv`
carries the version as `prompt_version` (after `task`; empty where the record names none). Readers:
- the session checker keys the prompt-token history by it, beside `model_file`: the first sitting on the
  new text reads "prompt history: none … at prompt version noref-2026-10-19", a note, not a HOLD against
  the old text's counts;
- `scripts/regression_watch.py` and the dashboard page compare a point only with points of its own version, as decode
  compares only within its regime: the first point on the new text is compared with nothing
  (`prompt_changed`, "prompt changed from the previous point (none → noref-2026-10-19): not compared", the
  line broken there), so the change never reads as a regression and queues no retake; later sittings compare
  among themselves. A retake whose previous point ran another version is not judged;
- `./bench regress` and `./bench digest` compare no number across the change: a baseline on one text and a candidate on the
  other are "not comparable: the task is run in another way", so the release-regression matrix's 1K rows give no verdict there;
- ExecuTorch's `llama_main` reads a prompt rendered once on the host with the model's chat template
  (`<pte stem>.prompts/<task>.chat.txt`, `scripts/executorch/make_prompts.py`); `parsers.executorch_inputs`
  refuses a render whose `prompts.json` `sourceSha256` is not the repository file's and prints the re-render
  command, so a stale render never runs the old text under the new version.

Prompt tokens on the new text (Mac Studio M4 Max, the yardstick rebuilt with the change, one launch per cell,
2026-10-19 12:28–12:30 JST; a prompt check, its speeds are not used; the dir stays out of the summary). The old
tail's counts and replies are those cells' records in the same day's sittings: llama.cpp from
`2026-10-19-dashboard-v1-m4max-llama-b11721-mac`, MLX from `2026-10-19-mlx-gemma4-file-mac`, LiteRT-LM from
`2026-10-19-dashboard-v1-m4max-0180-rebuilt-mac` (the stored reply keeps 200 characters).

| Cell | prompt tokens, old tail → new | generated (budget 256), old → new | the stored reply on the new tail |
|---|---|---|---|
| llama.cpp b11721, `unsloth/gemma-4-E4B-it-GGUF` Q4_K_M (jinja, thinking false) | 1,106 → 1,123 | 86 (stopped: "I am sorry, but the passage you provided is placeholder …") → 256 | "Here are 25 distinct things on-device AI lets a phone do that a cloud model cannot: 1. **Real-time Voice Transcription without Latency:** …" |
| MLX, `gemma-4-e4b-it-qat-OptiQ-4bit` | 1,107 → 1,124 | 256 (opens "… the provided text is a block of repetitive "Lorem Ipsum" …") → 256 | "Here are 25 distinct things on-device AI lets a phone do that a cloud model cannot: 1. **Real-time Voice Transcription Offline:** …" |
| LiteRT-LM v0.18.0, `gemma-4-E2B-it-litert-lm` | 1,106 → 1,123 | 256 (opens "The provided text is placeholder "Lorem ipsum" text …") → 256 | "Here are 25 distinct things on-device AI lets a phone do that a cloud model cannot: 1. **Real-time, low-latency voice commands:** …" |
| llama.cpp b11721, `unsloth/Qwen3-1.7B-GGUF` Q4_K_M (jinja, thinking: the template's default, on) | 1,338 → 1,355 | 256 → 256 | "<think> Okay, the user wants me to list 25 distinct things that on-device AI can do that a cloud model can't. …" |

Every record carries `conditions.promptVersion` `noref-2026-10-19`; the new tail adds 17 tokens on both vocabularies
(92 bytes). The two llama.cpp launches end in the known Metal teardown abort after their record (`FAILURES.txt`).

The flip. The merge, the Mac yardstick switch (`.build/dd-mac`), the iPhone install and the re-render of the
six Mac ExecuTorch Qwen3 prompts happen together, between sittings: the Android, DDP and Mac Python drivers read
the prompt file from the checkout and the yardstick and the app build the text into the binary, so a Mac
sitting on the merged checkout and the old yardstick would run ONNX Runtime GenAI and ExecuTorch on the new text
and the yardstick arms on the old one. Each record's version still names what it ran. Date: 2026-10-20, merge 40e2aec6; the rebuilt yardstick and app
follow it once the Mac measurement window is free.

Back out: give the 1K task back its old tail and no version (the generator's `PROMPTS` entry without
`tail=NOREF_TAIL` and its `VERSIONS` line removed; the Swift definition without `tail:` and `promptVersion:`),
regenerate with `python3 scripts/gen_task_prompts.py`, rebuild the yardstick and the app, re-render the
ExecuTorch prompts. Records then carry no version and compare again with the records before 2026-10-19 (the
same text); the page marks the break back.
- 2026-10-20, slot i4: `litert-community/LFM2.5-2.6B` fails the same way as LFM2.5-1.2B. In short chat the engine is
  not created, 2 of 2 launches: the GPU delegate refuses two DYNAMIC_UPDATE_SLICE ops ("Updated_slice shape must be
  less or equal to the array to update", updated_slice [18102464] / [18641024] against [1867264] / [1864672]), 120 of
  936 operations go to the GPU and 816 to the CPU, and the engine's fully-delegated hint fails it ("Hint fully
  delegated to single delegate is set, but the graph is not fully delegated"). The same file's native `benchmark()`
  runs on the GPU, 4 of 4 at nominal (1024 / 256 at context 2048: prefill 1,096-1,101 tok/s after the cold call's
  869, decode 34.4-34.5 tok/s); without a task record of the model the import leaves it NATIVE_IMPORT_PENDING.

## Open questions

1. Qwen3 LiteRT artifacts per backend. 0.6B rows used `qwen3_0_6b_mixed_int4`
   (continuity with the existing rows and anchors) until 2026-10-19; since then
   they run `Qwen3-0.6B_dynamic_wi4b32_afp32` (the GPU-graph build, 0.33 GB) on
   both backends (section "Qwen3 0.6B LiteRT-LM file (2026-10-19)"). 1.7B
   follows the card: wi4b32 on GPU, INT8 on CPU.
2. The Gemma 4 `-gpu.litertlm` variants published 2026-08-07 (E2B 2.0 GB, E4B
   2.97 GB) are undocumented on the cards; the GPU rows keep the standard
   files.
3. Second task: the 1024/256/ctx-2048 column is in the weekly set since
   2026-10-06 for LiteRT-LM, llama.cpp and MLX (section "Second task in the
   weekly set").
4. Devices: the cells file is device-agnostic.
5. Qwen3.5 / LFM2.5 — the placeholder rows are ready to
   uncomment (Apple-side LiteRT catalog entries for Qwen3.5 still to add).
6. iPhone MLX E4B: the QAT OptiQ build (6.5 GB) is killed at load on the
   iPhone 17 Pro. Since 2026-10-19 the OptiQ row stays with its reason and the
   5.1 GB PTQ 4-bit row (a different recipe from the OptiQ row, disclosed) runs
   beside it on every Apple device (section "MLX Gemma 4 file (2026-10-19)").
7. Long-context cells on the `mixed_int4` Qwen3 files: their 2,048-entry KV
   cannot hold a 2K prompt plus a 256-token reply, and `maxNumTokens` above
   the exported size runs with invalid decode results instead of an error
   (2026-09-18 Mac leg above). Of the 0.6B and 4B rows, only 0.6B had a
   wider-cache build (wi4b32) then.
8. Qwen3-1.7B on the Galaxy S26 GPU at the 1K prefill (2026-10-06). The GPU
   row's file, `Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm`, failed the text
   check on every iteration of its three `long-context-1024-gen256` launches
   (prompt 1,338 tokens, `--max_num_tokens=2048`, LiteRT-LM v0.16.0
   `litert_lm_advanced_main`; hand-run round-mode campaign
   `results/raw/2026-10-06-dashboard-longctx1024-v1-s26-a2-android/`,
   `NOTES.md`): `text-off-task-screen` — fluent text that never takes up the
   question (the cold iteration stops after 116 tokens, the warm one runs the
   256-token budget), no `Invalid decode` line. The CPU row of the same
   sitting (INT8 `Qwen3_1.7B.litertlm`) stays on the task. The same GPU file
   fails at the 2K prefill too, where it decoded 256 newline tokens
   (`exclude=s26-gpu-garbage-text-at-2k-prefill` in
   `matrices/dashboard-longctx-v1-android-s26.cells`): the same kind of
   finding, now at 1K. The cells file stays as it is — the rate leaves the
   dashboard through the text-check-rule (`methodology/fairness-rules.md`
   §12), the records stay in raw. Not known: whether another Qwen3-1.7B
   file or setting answers a prompt of about 1.3K tokens on the Android GPU
   with v0.16.0.

## Qwen3 1.7B and 4B GPU-composite files on LiteRT-LM 0.19.0 (2026-10-29)

On the Galaxy S26 with the PyPI litert-lm-api 0.19.0 Android wheel on the phone's CPython (not this repo's Android
build; console logs only, no records: `results/raw/2026-10-29-t1c-qwen3-0190-s26-android/`), litert-community's
`Qwen3-1.7B_dynamic_wi8_afp32_gpu_composites.litertlm` and `Qwen3-4B_dynamic_wi4b32_afp32_gpu_composites.litertlm`
built the OpenCL engine with every node on the GPU and ran the protocol 1024 / 256 at 2,063.7 / 29.69 and
525.6 / 19.54 tok/s (prefill / decode, median over 3 processes), against 516.1 / 15.39 for `Qwen3_1.7B.litertlm` and
368.9 / 18.86 for `qwen3_4b_mixed_int4.litertlm` in the same holds. On 2026-10-31 those two names took the
GPU-composite exports (Hub commits ebb4eef4 and 965e091f; that dir holds no run of those bytes), so from the first
sitting on the v0.19.0 pin the 1.7B CPU cells and both 4B cells run other bytes under the same names; the 1.7B GPU
cells' `Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm` did not change (1,187.0 / 38.80 on the protocol, in its own hold
that day).

## Windows column (2026-11-05)

`matrices/dashboard-windows-v1.cells`, one laptop (Core Ultra 9 386H, RTX 5080 Laptop), Gemma 4 E2B / E4B and Qwen3
0.6B / 1.7B / 4B (the Qwen3 rows from 02:56 JST on 2026-11-07, the E4B rows from 06:51 JST that day, the `adapter=igpu` rows from 13:26
JST that day), `short-chat`,
run by hand over SSH (`windows/README.md`). It is not in `dashboard-text-v1.cells`: the night job has no Windows
device, so its campaign names carry no `dashboard`. The dashboard page reads its rows by platform instead (since
2026-11-10: every admitted `windows` row, whatever its campaign name, `arm_row` taking each cell's latest session as
this repo's own column does), so a by-hand Windows sitting reaches the page as its cells' newest session as soon as its
records are committed; a sitting that is not meant for the page is kept out by `SESSION.json` `"admitted": false` or by
leaving its records out of the commit, not by its name. Render the column with
`python3 scripts/render_dashboard.py --cells matrices/dashboard-windows-v1.cells`.

| row | engine | file | allocation |
|---|---|---|---|
| `litert-lm-cpu` | LiteRT-LM v0.19.0, built on the host | `gemma-4-E2B-it.litertlm` | 2048 |
| `litert-lm-gpu` | same, the accelerator built from source, Direct3D 12 on the discrete GPU | `gemma-4-E2B-it.litertlm` | 2048 |
| `litert-lm-gpu-igpu` | the `litert-lm-gpu` row's exe and file on the integrated GPU (`adapter=igpu`: Windows' per-app graphics preference `GpuPreference=1;`, set by the job before each run and removed after) | `gemma-4-E2B-it.litertlm` | 2048 |
| `litert-lm-npu` | same, the Intel dispatch on OpenVINO 2026.4.1 | `gemma-4-E2B-it_intel_PTL.litertlm` | fixed at export: 4096 |
| `llama.cpp` | b11721 release asset | `gemma-4-E2B-it-Q4_K_M.gguf` | 2048 |
| `llama.cpp-gpu` | b11721 Vulkan release asset, on the discrete GPU | `gemma-4-E2B-it-Q4_K_M.gguf` | 2048 |
| `llama.cpp-cuda` | b11721 CUDA 13.4 release asset, with that release's CUDA runtime zip, on the discrete GPU | `gemma-4-E2B-it-Q4_K_M.gguf` | 2048 |

The Qwen3 blocks and the Gemma 4 E4B block run six of these arms on the files the Android rows of
`dashboard-text-v1.cells` load, by the same catalog ids, all at an allocation of 2048. They have no `litert-lm-npu`
row: the Qwen3 repos and the E4B repo publish no Intel bundle.

| model | `litert-lm-cpu` | `litert-lm-gpu`, `litert-lm-gpu-igpu` | `llama.cpp`, `llama.cpp-gpu`, `llama.cpp-cuda` |
|---|---|---|---|
| Qwen3 0.6B | `litert-community/Qwen3-0.6B`: `Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm` | the same file | `unsloth/Qwen3-0.6B-GGUF`: `Qwen3-0.6B-Q4_K_M.gguf` |
| Qwen3 1.7B | `litert-community/Qwen3-1.7B`: `Qwen3_1.7B.litertlm` | `Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm` | `unsloth/Qwen3-1.7B-GGUF`: `Qwen3-1.7B-Q4_K_M.gguf` |
| Qwen3 4B | `litert-community/Qwen3-4B`: `qwen3_4b_mixed_int4.litertlm` | the same file | `unsloth/Qwen3-4B-GGUF`: `Qwen3-4B-Q4_K_M.gguf` |
| Gemma 4 E4B | `litert-community/gemma-4-E4B-it-litert-lm`: `gemma-4-E4B-it.litertlm` | the same file | `unsloth/gemma-4-E4B-it-GGUF`: `gemma-4-E4B-it-Q4_K_M.gguf` |

Reading the rows. A row whose launches made four conversations or more reads the middle one of conversations 2 to 4, with the
first one beside it as the cold number. With fewer it reads the first, for either runtime: LiteRT-LM's launches of two, whose
second stays in the records as warm, and a llama.cpp record without `conditions.countedPass`, which holds one
(`methodology/fairness-rules.md` cold-warm-split). What follows was written before that rule, when the headline regime was cold for
both, as on Android: a fresh process's first conversation. Each sitting starts with the engines' caches removed, so run 1 of
the LiteRT-LM rows and of the Vulkan rows is not admitted (`firstEver`), which is why the rows have `runs=3`; the
llama.cpp CPU rows admit all three. Run 1 of the CUDA rows is not admitted either (the runner marks run 1 `firstEver` on
every llama.cpp row that has a `backend=`): in the first two sittings with a CUDA row (`2026-11-06-windows-cuda-s1`,
`-cuda`), Gemma 4 E2B's run 1 read 5.2 and 6.9 % below the median of that row's other two runs. The page's prefill and TTFT
columns read the headline regime too (`arm_row`, from 2026-11-06), so on LiteRT-LM's rows they are a fresh process's
first conversation: on Gemma 4 E2B's GPU row about a second to the first token at about 20 tok/s, on Gemma 4 E4B's
about 2.7 s at about 7.5 tok/s. The warm records hold the second conversation's figures (`firstTokenLatencyMS`,
`promptTokensPerSecond`): about 20 ms and about 1200 tok/s on E2B's GPU row on 2026-11-05, 50 to 60 ms and 410 to
490 tok/s on E4B's in its two sittings. On the Qwen3 rows of LiteRT-LM each conversation's prefill ran as two calls, the prompt's
19 tokens and then 2 more (the logs' `Prefill Turn 1` and `Prefill Turn 2` lines), and a call's time did not follow
its token count: after a process's first call, the 2-token calls and the second conversation's 19-token call took
about the same time (over both Qwen3 sittings, the two kinds together: 2.2 to 2.3 s, 2.0 s and 12.4 to 12.7 s on the
0.6B, 1.7B and 4B CPU rows; 16 to 19 ms, 43 to 53 ms and 122 to 138 ms on the GPU rows). The rows' cold prefill rate
is the 19 tokens over the process's first call (the first conversation's `Prefill Turn 1`), not a per-token cost; on
the 4B CPU row, whose first call took 16.1 to 16.4 s, it reads 1.2 tok/s, below that row's decode rate.

Which forms these are, and why, is in `windows/README.md` ("What a Windows machine does differently"): the GPU file,
the accelerator, the thread counts and YNNPACK, and which CUDA asset the CUDA rows run. Fifty-four sittings were
taken: two on 2026-11-05 (`2026-11-05-windows-s1`, `2026-11-05-windows`), five on 2026-11-06 (`2026-11-06-windows-drift-s1`,
`-drift2-s1`, `-drift2`, `-drift3-s1`, `-drift3`), two with the CUDA row just after midnight JST on 2026-11-07
(`2026-11-06-windows-cuda-s1`, `-cuda`, named for the UTC date of their records), two with the Qwen3 rows at 02:56
and 03:57 JST on 2026-11-07 (`2026-11-07-windows-qwen3-s1`, `-qwen3`; their records' UTC date is 2026-11-06), two
with the Gemma 4 E4B rows at 06:51 and 08:10 JST that day (`2026-11-07-windows-e4b-s1`, `-e4b`; their records' UTC
date is 2026-11-06, and 2026-11-07 for the second's last 38), two sittings of the five `adapter=igpu` rows alone,
at 13:26 and 13:43 JST that day (`2026-11-07-windows-igpu-s1`, `-igpu`), four with Gemma 4 E2B's five rows at
16:17, 16:32, 16:46 and 17:02 JST that day, alternating the executor's two ways of waiting for the job
(`2026-11-07-windows-wait-poll-1`, `-session-1`, `-poll-2`, `-session-2`), four with its four GPU rows at 18:17,
18:37, 18:54 and 19:12 JST that day, alternating the job's NVIDIA reads while the engine runs on and off
(`2026-11-07-windows-gpuread-on-1`, `-off-1`, `-on-2`, `-off-2`), eight with two of its GPU rows at a time from
01:47 to 07:10 JST on 2026-11-08, alternating the job's wait between its NVIDIA read and a GPU row's engine start
(`2026-11-07-windows-gpuwait-off-a1`, `-on-a1`, `-on-a2`, `-off-a2`, `-off-b1`, `-on-b1`, `-on-b2`, `-off-b2`, named
for the UTC date of their records), two with its `litert-lm-gpu` row alone at 12:08 and 12:18 JST that day
(`2026-11-08-windows-gpuwait-on-c1`, `-on-c2`), five with one model's four GPU rows each at 14:57, 16:00, 16:12,
16:51 and 17:58 JST that day (`2026-11-08-windows-gpu-q06`, `-q17`, `-e2b`, `-q4b`, `-e4b`: Qwen3 0.6B, Qwen3 1.7B,
Gemma 4 E2B, Qwen3 4B and Gemma 4 E4B), one with the five Gemma 4 E2B rows of the 2026-11-05 sittings at 21:27 JST that
day (`2026-11-08-windows-drift4-s1`), three with one model's two GPU rows whose cells read past the 5 % spread bar in
those five, at 00:15, 00:20 and 01:34 JST on 2026-11-09 (`2026-11-08-windows-gpu-q06-r2`, `-q4b-r2`, `-e4b-r2`, named
for the UTC date of their records), two with those five Gemma 4 E2B rows again at 21:27 and 21:41 JST on 2026-11-10
(`2026-11-10-windows-drift4-s1`, `-drift4`), and ten that took every cell again, one model's LiteRT-LM rows or
llama.cpp rows each, from 23:13 JST on 2026-11-10 to 00:51 JST on 2026-11-11 (`2026-11-10-windows-qos-q06-litert`,
`-q06-llama`, `-q17-litert`, `-q17-llama`, `-e2b-litert`, `-e2b-llama`, `-q4b-litert`, `-q4b-llama`, `-e4b-litert`,
`-e4b-llama`, named for the UTC date of their records); each stands alone, none are pooled, and the column shows each
cell's latest, which is now one of those ten for every cell. How far the rows moved between them is in
`windows/README.md` ("Reproducibility").

Since commit 1289e714 (2026-11-09) the job sets High QoS on each engine process by default (`windows/README.md`,
"Run"). Of the sittings above, only the ten `2026-11-10-windows-qos-*` ones ran with it, with the job of commit
9ffa57be, whose quiet gate reads the CPU time of all processes, not the `_Total` `% Processor Time` counter; the two
`-drift4` ones of 2026-11-10 ran with it off.

Since commit 54b5940c (2026-11-08) the job waits 2 s after its NVIDIA read before it starts a GPU row's engine
(`windows/README.md`, "Run"); of the sittings above, only the four `2026-11-07-windows-gpuwait-on-*` ones, the two
`2026-11-08-windows-gpuwait-on-*` ones, the five `2026-11-08-windows-gpu-q06` to `-e4b` ones, the three `-r2` ones,
the three `-drift4` ones and the ten `2026-11-10-windows-qos-*` ones ran their GPU rows with that wait, and each of
the column's 20 GPU cells now shows one of those ten. In the eight `2026-11-07-windows-gpuwait-*`
sittings, which alternated it on two of Gemma 4 E2B's GPU rows at a time ("Reproducibility"), the cold decode median
read 24.7 and 27.2 % lower with the wait on
`litert-lm-gpu` (all four of its sittings past the 5 % spread bar) and 13.6 and 11.1 % lower on `llama.cpp-cuda`, and
within 3.6 % either way on `llama.cpp-gpu` and `litert-lm-gpu-igpu`, and the cold prefill median lower on all four GPU
rows in both of their pairs (by 4.0 to 48.1 %): a GPU row's later sitting can read lower for the wait alone, on the
same machine.

## Linux column (2026-12-23)

`matrices/dashboard-linux-v1.cells`: the Windows column's models on the CPU of a Linux x86-64 machine, each file at a
named Hub commit, platform `linux`, measured once a week by the machine's own firing (`scripts/linux_week.py`; the device entry
`linux-cpu` of `ops/dashboard-v1/schedule.json` names the CPU model the column stands for, and nothing is measured on another).

- **Engines:** llama.cpp's release archive and LiteRT-LM's Python package, from `ops/linux-engines.json` with their SHA-256
  (`scripts/linux_engines.py --register ENGINE TAG` adds a release). A `beside=TAG` row runs that registered release right before
  or after the pinned row it copies, pinned first on one row and new first on the next; `version-trigger` writes these rows. A new
  release that fails is a line of the campaign's `HOST.json` and never holds the pinned rows up: its row is left out when the
  pinned rows still to come, measured by the longest launch so far, would no longer have their time.
- **Tasks:** `native-benchmark-1024x256` and `short-chat` for both engines. LiteRT-LM's short chat is one message in a new
  conversation of its Python package on one engine, read in one prompt pass (`metrics.prefillTurns`; another number is refused);
  its first token is read from the engine's clock, from the message on (`metrics.firstTokenLatencyMS`), and its first text,
  which can be some tokens later, stands beside it (`firstTextLatencyMS`). `metrics.firstStepAtMostMS` on both tasks: the time to
  the first token less the prompt's. llama.cpp's first token is the end of its prompt clock, which starts behind its chat
  template and tokenizer; LiteRT-LM's time holds both. The two are shown and have no order.
- **CPU weight cache.** LiteRT-LM keeps one per package and model file. A missing cache takes one extra launch and about
  the size of the file again. The launch that writes it stays in the records and does not count. Both tasks use the same
  weights. A counted launch must log a load and leave the file unchanged. When a release runs beside the pin, the time
  left for the pin includes its missing caches. The queue allows 20 GiB and 130 minutes for measurement.
- **Launch:** one process, one cold run and three warm ones, on the physical cores of one socket. Each pinned row has two counted launches: the list
  runs forward, then backward, so that the engines take turns. The number of a launch is the middle one of its three warm runs, the
  column's number the middle one of its launches (of two: their mean). A second launch that has no time left is left out, the short
  chats' first; a row with one launch has no order beside another.
- **Threads:** llama.cpp runs on its own default number, one per physical core, here 8 (a row without the word). LiteRT-LM runs on 6
  (`cpu-threads=6` on its rows) and not on its own default of 4, because it does the whole 1,024/256 task faster with them: in 7.8 s
  instead of 8.7 on Qwen3 0.6B and in 8.8 s instead of 9.2 on Gemma 4 E2B (measured on this machine on 2026-12-23, two launches
  each). With 8 threads it took 7.9 and 8.7 s. The prompt is read 30 to 39 % faster with 6, the reply itself comes 1 to 3 % slower.
  The short chats run on 6 as well and were not tried separately. llama.cpp took longer with 4 and with 6 threads than with its own
  8 on both models.
  Another number of threads is another way of measuring, so the rows of both engines begin a new series with it. The runner passes
  both numbers and keeps both engines to one hardware thread of each physical core. The Windows column's LiteRT-LM runs on 4
  threads; its text rows are cold.
- **Alone:** the machine is not used for this list alone. A launch starts after three one-second readings in a row with
  at most 0.25 cores in use. While it runs, all CPU time that is neither the engine's nor the runner's is read twice a second, with
  the CPUs the engine may use. The prefill and the decode are judged separately. The runner sets a launch aside if either
  phase averaged more than 0.25 cores of other work or the readings covered less than three quarters of it. It does the same
  if the engine could use other CPUs than the record names. A phase shorter than a second is judged on the second it ends with.
  When the runner sets a launch aside, the host log names up to three other programs that used the most CPU time.
  It gives only their short names.
  If none of three tries ran alone, the launch is disturbed. After the second launches, the runner tries the disturbed
  pinned rows in list order for up to two more rounds, as time allows. A row that gets its first launch in a round gets
  its second at the end of that round. A release beside the pin gets no extra round. `HOST.json` lists each extra attempt
  and its reason in `retriedLaunches`. If the host stays busy in an extra round, the runner stops trying and keeps the
  measurements it has. Only pinned rows still missing a launch keep a line in `FAILURES.txt`.
  Each record carries `othersCoresPrefill` and `othersCoresDecode`, `othersCores` for the
  whole run with the load before it, the highest reading as `othersCoresPeak`, and the clock (`cpuMHzMedian`). Why 0.25: with
  0.3 to 0.4 cores beside them, runs on this machine lost up to 3.5 % of their decode speed, and one with 0.2 to 0.3 beside its
  prefill 13.5 % of that.
  One list at a time: another one on this machine ends at once and says who is at work; the same one, started a second time, waits
  for the first start's end.
- **What a record names:** the model file's SHA-256 (`model.sha256`), the engine's release and its SHA-256, the way of measuring
  (`metrics.harnessStamp`, a new word whenever the runner measures in another way or an engine gets another number of threads) and the system with its build
  (`device.systemVersion`, `systemBuild`, `systemDistribution`). llama.cpp's own log (`-lv 4`) names its threads, the CPU's
  features, the packed weights and the cache.
- **Anchor:** the first two Qwen3-0.6B benchmark rows normally open and close the list. If an anchor starts after the list,
  `HOST.json` says so next to its start and end speeds. The same limits apply. The session is admitted
  when they read within `drift_pct` of their start and, on the same release and the same way of measuring, within `session_pct`
  of the last admitted session.
- **A row without a number:** the list is posted with the rows it has, and measured a second time at the week's next slot. The
  ledger line names how many rows have no number and the first one's reason.

## llama.cpp protocol rows: two launches per run (2026-11-16)

On an attached phone, a llama.cpp `native-benchmark-<P>x<D>` run is two llama-bench launches (`android/bench/run_cell.py`
`LLAMA_BENCH_PHASES`): the prefill launch, `llama-bench -m <model> -t 4 -p 1024 -n 0 -o json`, and, after a cooldown,
the decode launch, `llama-bench -m <model> -t 4 -p 0 -n 256 -d 1024 -o json`. The cooldown is the one the runner keeps
before the row's launches (`run_campaign.launch_cooldown`): the row's `cooldown=`, else `COOLDOWN` (120 s), and
`COOLDOWN` in round mode. With `-d 1024` llama-bench fills a 1024-token context before each repetition's timer starts,
so the 256 tokens are timed on top of that context. Each GPU or NPU side build (`<tag>-snapdragon`) runs the same two launches with its own flags on both (`-t <its script's> -ngl 99 [-ub 1024] --device GPUOpenCL | HTP0`). Before, a run was one
launch, `-p 1024 -n 256`: llama-bench ran its prefill test and then its decode test in one process, and the decode test
started from an empty context (`n_depth` 0). The protocol names LiteRT-LM's `benchmark()` entry
(`methodology/protocol-gemma4.md`, "The spec"), which runs one conversation: the 1024-token prefill, then the 256-token
decode. The two launches time llama-bench's decode at the same depth, and the decode launch gets its own wait for the
CPU clock ceilings and its own reads of them. A decode on a 1024-token context can read lower than one on an empty
context: each token reads the KV of the 1024 tokens before it.

A run is still one record. `conditions.launches` holds the two launches in order (command, start, exit code, thermal,
screen and battery reads, CPU ceilings, and the tests of that launch's JSON); the prefill rate comes from the first
launch and the decode rate from the second. `conditions.cpuMaxFreqMHz` is, per policy, the lower of the two launches,
`conditions.cpusAllowedList` the union of their CPUs, and `cpu-capped` / `cpu-capped-at-start` are set when either
launch has them. A launch whose JSON is not the one expected test (`prompt-token-count-mismatch`,
`decode-token-count-mismatch`, `decode-depth-mismatch`) gives no rate, and the run fails. The raw log holds both
consoles.

`harnessStamp` is `2026-08-android-cli-v1+llama-bench-d1024`, and the summary's `harness_stamp` column separates the two
forms. A llama.cpp `native-benchmark-*` record without the suffix is in the one-launch form. Among them: the Galaxy
S26's llama.cpp CPU records of 2026-10-06 (build b8999,
`results/raw/2026-10-06-dashboard-protocol1024-v1-s26-{a1,a2,a3g,b1g}-android`) and its GPU / NPU side-build records
of 2026-10-08 (`results/raw/2026-10-08-dashboard-npu-v1-s26-{qwen06,qwen17}-bench-android`). They are not re-labelled;
those rows keep these numbers until measured again. On DDP the same two launches run (`docs/ddp-integration.md`). The weekly set held no such row then; since 2026-12-23 it does (`docs/dashboard-recurring-job-v1.md` §13).

The prefill launch carries `-r 1` and the decode launch `-r 2`, and the last repetition of each is the
rate: the one with a whole pass before it (`methodology/fairness-rules.md` same-pass-rule). A record whose commands have no `-r` holds the mean of llama-bench's default five.
`conditions.launches[].llamaBenchTests[].samples_ts` keeps every repetition a record has. The summary reads the older
records the same way from their logs (`bench_pass`, `prefill_tps_mean`, `decode_tps_mean`), so `harnessStamp` does not
change and a series is not cut. In the one-launch records above, the decode test follows six
prompts of 1,024 tokens, and `bench_pass` reads `decode 2 of 5 after 5 prompt passes`.

## Two apps on the iPhone

The iPhone app holds one version of each engine, and the phone holds one of the bench's apps at a time: a new version is measured
beside the pinned one by changing the app twice in one run.

- **The apps.** `scripts/build_ios_apps.py` builds the app with the pinned engines of environment.lock.json and, from the same commit
  with the same Xcode, one with a single engine at another version. Each has a number of its own (`CFBundleVersion`, 20261224.1),
  which the phone reports and every record carries (`device.appBuild`), and keeps LiteRT-LM's caches in a folder of its own.
- **The sitting.** `scripts/iphone_beside.py sit` runs the short list (matrices/iphone-beside-v1.cells) in four blocks: pinned new new
  pinned. Every row gets the order old new new old, as a pair on the Mac, and is closed by the same rules: each launch passes the
  gate, the two launches of one version agree within 5 %, and nothing but the engine differs in the records. Before each block one
  launch per model counts for nothing, then the phone rests as long as before a row. Only rows whose four launches end in time run.
- **What it leaves.** The campaign folder holds all four blocks under `compare.json`. When a pair counts, the sitting also
  writes `results/raw/<day>-dashboard-v1-<key>-beside-<engine>-<version>-ios/`. Its `device-jsonl/` holds just the four
  launches of each counted row, byte for byte. The two new launches have `__beside<version>` in their names. The summary
  reads this folder once. The check matches both app numbers, stamps and record ids to `beside_pairs.json` and checks
  the launches again. Read `BESIDE.txt` for refusals. A failed reply or engine failure beside a good pinned run can reach
  `beside-failures.csv` even though the row gives no speed.
- **The way back.** `scripts/iphone_app.py` writes a note before the first install and takes it away when the phone has said that
  the week's app is back. Whoever takes the phone and finds the note brings the week's app back first, or does not start. The way
  back waits for nothing; the other installs wait at most five minutes for a measurement of the computer to end.
- **In the weekly job.** With `"beside": {"cells": ..., "until": "HH:MM", "sittings": N}` in the phone's entry of
  ops/dashboard-v1/schedule.json, a morning whose list ends early enough goes on with the newest app of an engine, until each row
  has N pairs. An iPhone row in a cells file takes no `beside=`. The phone makes one part of its week a morning, and only a short
  part leaves that time: the shortest goes first while a version waits, so that the version is measured the morning after its
  app is built, and last while none does.

**Building once a day.** Use the measuring checkout with its pinned libraries in `ios/BenchmarkApp/Vendored`, Xcode,
XcodeGen and a signing profile for the app on this phone. Set `BENCH_IOS_SIGNING` to the path of a JSON file with
`identity` (the certificate's SHA-1) and `profile` (the absolute path of the mobileprovision). The shelf defaults to
`.build/ios-apps`. If you set `BENCH_IOS_APPS`, give the same absolute path to the build, the phone job, the release
road and the morning check. To start a week with a numbered app, run

```sh
python3 scripts/build_ios_apps.py prepare --work .build/ios-week pinned
python3 scripts/build_ios_apps.py build --work .build/ios-week pinned
python3 scripts/iphone_app.py weekly --device "$UDID" --number "$NUMBER"
```

Use a fresh work folder for a new commit. NUMBER is the number the build printed. The next job restores this app if needed.
Schedule the following in the same checkout once a day outside the Mac's measurement hours, for example at noon with a
LaunchAgent whose WorkingDirectory is this checkout and whose environment includes the signing file and the tools' PATH.

```sh
git fetch origin main
python3 scripts/build_ios_apps.py due
```

`due --dry-run` lists the work. For each engine on the short list, the newest version measured beside the pin on
`origin/main` gets one app from the week's commit. A cut build resumes in `.build/ios-due` or the same `--work DIR`.
Exit 75 means try again after the missing files appear or put a matching numbered app on the shelf. Two failures for
the same reason stop that build until the version or the week's commit changes (exit 1, `<key>.due` beside `builds.tsv`).
Completed builds release their work folders. The shelf keeps the latest automatic build per engine, unfinished pairs,
the way back and all apps built by hand.

After a new app for the week: `python3 scripts/iphone_app.py weekly --device UDID --number NUMBER`. For an app without a number, which
is told by its place on the phone alone, `--app PATH.app`; `--tell FILE` then keeps the output of its last install, which names that
place, where another program looks for it.
