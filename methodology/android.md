# Android measurement semantics — what transfers from the Apple lane and what does not

The Android column shares the schema (result.v1), the accumulation layer, the
regression rule, and the fairness rules. The measurement *mechanics* differ;
every difference below is disclosed here once so tables don't have to.

## Arms

| arm | recorded runtime | acquisition | backend |
|---|---|---|---|
| LiteRT-LM | `litert-lm-cpu` / `litert-lm-gpu` / `litert-lm-npu` | per-release bazel+NDK source build (`android/scripts/build_litert_lm_main.sh`) — releases ship no arm64 Android binary (none from v0.12.0 to v0.21.0 of 2026-12-17); upstream build bug + fix flag: google-ai-edge/LiteRT-LM#3247 (closed 2026-09-22) | cpu, gpu (ML Drift .so set). NPU (`litert-lm-npu`, Galaxy S26): an own runtime build with the Qualcomm dispatch libraries (a side build, cells `engine-build=`) and an own SM8850 export (Qwen3 0.6B only), `use_hw_cache_update_for_npu` off; a launch counts only when the engine's own lines show the NPU chosen, registered and dispatched to; the other models `exclude=` with the reason — `docs/dashboard-cells-v1.md` "LiteRT-LM on the NPU" |
| llama.cpp | `llama.cpp` (CPU) / `llama.cpp-npu` / `llama.cpp-gpu` | official `llama-<tag>-bin-android-arm64.tar.gz` or `llama-<tag>-bin-android-arm64-snapdragon.tar.gz` | By default `android/phone-settings.json` selects the Snapdragon CPU archive on the Galaxy S26, Pixel 8a and Pixel 11 Pro. Other phones default to `android-arm64`. See `engine-build=` and `ubatch=` below. On Snapdragon phones the NPU and GPU use the Snapdragon side build with the official wrapper’s settings for Hexagon HTP and Adreno OpenCL. The engine log must confirm the device. A complete memory sample showing the required GPU kernel library missing also disqualifies a run — `docs/dashboard-cells-v1.md` "NPU and Android GPU rows" |
| MLX / Core AI | — | Apple-only; render as n/a | |
| Cactus | — | phase 2 slot (`environment.lock.json` `arms.cactus.android: planned`) | |

Backend is part of arm identity (`litert-lm-gpu` vs `litert-lm-cpu`) because the
regression join key has no backend column — same convention as Core AI's
`-ane`/`-gpu` model ids on iOS.

The Maven `litertlm-android` AAR is the *official* Android artifact but exposes
only the Kotlin API (no CLI): using it means an instrumented APK harness. That
is the official-sdk-rule tension for this arm, recorded as a phase-2 option;
v1 measures the same engine through its command-line programs: `litert_lm_advanced_main`, and `litert_lm_main` for the
short chats before v0.21.0.

## Regimes

- One engine process per run = **cold** by this repo's definition (fresh
  process, caches on disk). A llama-bench protocol run is two processes and
  is recorded `coldRun=false` (below). The very first run per (model, backend)
  builds the
  ML Drift / OpenCL caches → labelled `firstEver`, reported separately, never
  as the engine's speed (cold-warm-split). Detection is automatic: a marker
  file on the device (`markers/<artifact>.<backend>.cachebuilt`, written after
  the first clean exit) — the caches live on the device, so host state cannot
  know whether this (model, backend) already compiled there. litert-lm, and
  the chat launches of the llama.cpp GPU side build (its OpenCL program cache:
  `markers/<artifact>.llama.cpp-gpu.<engine sha>.cachebuilt`, and a build whose
  cache directory holds no program reads as not built); the pinned CPU
  llama.cpp build and llama.cpp on the NPU keep no persistent compile cache
  (LiteRT-LM on the NPU keeps litert-lm's marker until a device run shows
  whether its AOT bundle builds anything). A marker can outlive the cache it
  speaks of (a cache deleted to make room), so since 2026-12-23 the launch's own
  log has the last word on LiteRT-LM's CPU arm: a launch that prints
  `XNNPack weight cache build for` is `firstEver` whatever the marker says
  (`parsers.builds_weight_cache`). A marker can also be missing where the cache is there: its name holds the engine build and the
  context length, the cache's does not. So since 2026-12-24 the summary asks the log of every LiteRT-LM launch on the CPU and the GPU,
  both ways (`build_summary.first_ever_of`): a launch that built the cache is out, marked or not, and one that read it back counts,
  marked or not. The mark stands where the log says nothing. `firstEver` rows stay in raw
  and in `device-runs.csv`, and are excluded from every metric pool
  (leaderboard `arm_row`, which `./bench digest` reads too). One-time cold-start
  behavior, verified on the S26 2026-08-31: a device whose caches predate
  the marker scheme labels its next run 1 firstEver anyway — conservative
  (one clean run leaves the pool once per (model, backend)), never the
  reverse (a cache build never pools as speed).
- **Text tasks count the second pass** (LiteRT-LM and
  llama.cpp; `run_cell.counts_second_pass`). One launch makes two full passes
  of the text on one loaded engine and reuses nothing of the first; each pass
  is a record, and the second is the one a number reads
  (`conditions.countedPass`). LiteRT-LM: `litert_lm_advanced_main
  --num_iterations=2`. llama.cpp: `android/bench/llama_two_pass.sh` starts the
  release's `llama-server` on 127.0.0.1 with `--no-cache-prompt`, one slot and
  the flags `llama-cli` had, sends the request `llama-cli` sends twice, and
  stops it. `llama-cli` runs the same server code in its own process, but its
  next turn reads the text from the prompt cache.
  - On the CPU the phone rests for 120 s between the passes with the engine
    loaded, because the clock ceiling falls while an engine works
    (`BENCH_SECOND_PASS_REST`; `conditions.restBeforeSecondPassSeconds` asked,
    `restBeforePassSeconds` measured). GPU and NPU arms do not rest, and
    neither does a LiteRT-LM build before 0.21, which has no flag for it.
  - Each pass is judged by the clock ceilings it ran under
    (`conditions.cpuMaxFreqPassMHz`); `cpuMaxFreqMHz` stays the launch's.
  - The first pass is kept as the cold number, and its record also holds
    `metrics.startToFirstWordMS`: from the start of the engine's program to the
    first word, by the wall clock, loading inside. llama.cpp's is the first
    visible text at the client; LiteRT-LM's (from v0.21.0) and ExecuTorch's
    `llama_main`'s the engine's first token, one or two reply steps earlier
    where a reply opens with a thinking tag.
  - A launch that builds the engine's caches is out with both of its passes
    (`conditions.launchFirstEver`), and the runner makes one more in its place.
    So is one whose two replies differ by more than one token
    (`reply-tokens-differ-between-passes`).
  - A number never mixes these records with those of the form before, and a
    cell without a valid second pass shows none (`render_leaderboard.arm_row`).
    `BENCH_TWO_PASS=0` runs the form before: one pass of `llama-cli`, and one
    of LiteRT-LM's short chat.
- ONNX Runtime GenAI and ExecuTorch make their two passes in programs of the
  bench's own over the unmodified libraries, because the makers' programs make
  one pass: `ortgenai_run --passes 2 --rest 120` (a new Generator per pass),
  `et_llama_passes` and `et_gemma4_passes` (`reset()` between the passes;
  `android/executorch/`). The numbers of each pass are those that the library's
  own report gives, in the maker's line. The Vulkan build of ExecuTorch has no
  such program yet: its text rows run with `BENCH_TWO_PASS=0`.
- **Every other run**: one pass a launch, a cold one. On `native-benchmark-*`,
  llama-bench repeats in one process (`coldRun=false`); a LiteRT-LM row is cold unless it has `regime=warm`, which counts
  the second of two iterations. ONNX Runtime GenAI and ExecuTorch XNNPACK use
  `regime=warm` for one full warm-up before the timed pass (`model_benchmark -w 1`
  and `et_native_warm --warmup`). Only runs in the same state are compared (`methodology/fairness-rules.md` same-state-rule).
  A llama-bench run of
  `native-benchmark-1024x256` is two launches: the prefill launch
  (`-p 1024 -n 0`) and, after a cooldown, the decode launch
  (`-p 0 -n 256 -d 1024`). The cooldown is the one the runner keeps before
  the row's launches (`run_campaign.launch_cooldown`): the row's `cooldown=`,
  else `COOLDOWN` (120 s), and `COOLDOWN` in round mode. With `-d 1024`
  llama-bench fills a 1024-token context before each repetition's timer
  starts, so the decode rate is timed on top of that context. Before each
  launch the runner waits for the CPU clock ceilings to be back
  and reads them during it, as for any launch
  ("Conditions pinned per run"). The run is one record: the prefill rate from
  the first launch, the decode rate from the second, both launches in
  `conditions.launches`, and `harnessStamp`
  `2026-08-android-cli-v1+llama-bench-d1024`. A llama-bench record without
  that suffix timed both tests in one launch (`-p 1024 -n 256`): the prefill
  test, then the decode test on an empty context. Since 2026-12-23 each launch
  stops after the repetition that counts, the one with a whole pass before it:
  the prompt's first (`-r 1`, after llama-bench's own warm-up) and the decode's
  second (`-r 2`, its warm-up is one token); an older record's come from its log
  (`methodology/fairness-rules.md` same-pass-rule).

## Metrics — measured vs absent (absent stays absent)

| metric | LiteRT-LM | llama-server (text tasks) | llama-bench |
|---|---|---|---|
| decode / prefill tok/s | engine-reported | engine-reported | engine-reported (`samples_ts`: decode the second repetition, prefill the first; same-pass-rule) |
| TTFT | engine-reported (excludes init, like iOS loadTime split), **computed, not measured**: the prompt's time + one mean decode step | the prompt's time, engine-reported (`prompt_ms`); absent with llama-cli | **absent** |
| first output token after the prompt | from v0.21.0 on measured, `firstStepMS` ([measurement.md](measurement.md) "TTFT") | **absent** | **absent** |
| prompt and reply length in tokens | engine-reported | from its log (`-lv 4`; Snapdragon builds already log on the CPU, other phone CPU builds from b10903 need `BENCH_LLAMA_LENGTHS=1` because the cost of logging is unmeasured). Other CPU runs print none: the prompt's was counted later with the same build and file ([models/llama-prompt-tokens.tsv](../models/llama-prompt-tokens.tsv)), the reply's from the stored reply with the tokenizer of the same file ([models/llama-reply-tokens.tsv](../models/llama-reply-tokens.tsv)) | the counts asked for |
| memory | driver RSS sampler (`/proc/<pid>/status` VmRSS, 0.5 s, median) → `memoryMedianResidentMB` (the summary takes the middle after the load, [memory.md](memory.md)); `memoryMedianMB` (phys_footprint) has **no Android equivalent — never fabricated**. Whether a GPU arm's device memory is in VmRSS depends on the GPU, and an NPU arm's buffers are not in it ("GPU memory and VmRSS" below); a side build's records (llama.cpp, LiteRT-LM on the NPU) note their device buffers in `provenance.rssBasis` | same | same |
| energy | manual only (batterystats delta, unplugged) — phase 2 protocol, owner-triggered | same | same |

### GPU memory and VmRSS

Measured 2026-11-20 on the Galaxy S26: 256 MiB allocations through OpenCL, Vulkan
and AHardwareBuffer in a small test process, and a LiteRT-LM GPU run of
Gemma 4 E2B (engine build `v0.19.0-pregpu`, its OpenCL path) through this
runner's command, read from `/proc/<pid>/status`, `smaps_rollup`, `smaps` and
`fdinfo`.

- Galaxy S26 (Adreno 840): memory allocated through OpenCL or Vulkan is not in
  VmRSS until the CPU writes it; the pages the CPU wrote enter VmRSS as
  RssFile. In the engine run the GPU mappings (`kgsl-3d0`) held 1,399 MiB, of
  which 134 MiB were resident.
- Check AHardwareBuffer allocations in `fdinfo` because VmRSS can miss shared buffers (dma-bufs).
- NPU: a llama.cpp NPU launch on the S26 (2026-10-07) peaked at a VmHWM of
  217 MiB with 406 MiB of weights and 448 MiB of KV cache in its HTP0 buffers
  (`android/bench/run_cell.py`).

VmRSS alone can miss GPU allocations. Adding the full GPU counter can count resident pages twice.

With `BENCH_GPU_MEMORY=1` a GPU launch's record has the GPU memory in fields of
its own (`android/bench/gpu_memory.py`, since 2026-12-23). It is off without
that: what the reads cost a launch's speed has not been measured yet.
`memoryPeakGpuMB` is the largest reading of the GPU counter; on Adreno, where that counter
leaves out the dma-bufs, those of the longest settled reading are added. To estimate the part outside VmRSS
(`memoryGpuNotInResidentMB`), the sampler uses the settled reading that lasted longest.
Adding that estimate to the resident peak gives only an approximate total. The readings
can come from different times, and the driver rules below can misjudge the overlap.
`conditions.gpuMemory` names the counter, or says why there is no number. Older
records have none and get none.

| GPU driver | counter | what it includes | of it in VmRSS |
|---|---|---|---|
| Mali (Pixel 8a) | `dumpsys gpu --gpumem`, the process's line | driver allocations and imported dma-bufs | the sampler counts driver allocations as resident and dma-bufs separately |
| PowerVR (Pixel 11 Pro) | the same | the same | the sampler assumes no overlap with VmRSS |
| Adreno (Galaxy S26) | size of the `kgsl-3d0` mappings in `/proc/<pid>/smaps`, plus the process's dma-bufs | OpenCL and Vulkan memory: each 256 MiB allocation above showed as 256 MiB of mappings | the pages the CPU wrote (the mappings' `Rss`) |

- `dumpsys gpu --gpumem` prints what the driver reports through the kernel's
  `gpu_mem_total` tracepoint. Qualcomm’s driver reports only
  the whole phone there.
- The files that would give a process's figure directly
  (`/sys/class/kgsl/kgsl/proc/<pid>/`) are closed to the adb shell on the
  Galaxy S26. `/sys/class/kgsl/kgsl/page_alloc` and Mali's `total_gpu_mem` are
  open and count the whole phone.
- A read is made when the process's VmSize has moved by 4 MB since the last one,
  and once more on the next quiet look, inside the 0.5 s sampler loop that reads
  VmRSS: during the load, and as a rule once after it. At most 30 are made while
  VmSize moves and 40 in all.
- `conditions.gpuMemory.reads` counts the good reads (`change`, `settled`), the
  `failed` ones and those `leftOut` at the limit. A launch has a number only when
  a quiet read was good and none after it failed or was left out. Without that
  `conditions.gpuMemory.absent` gives the reason, never the value of the load.
- `conditions.gpuMemory.driver` names the GPU driver. `/dev/dri/renderD*` is a
  node of several drivers, so PowerVR is read from the phone's `ro.hardware.egl`.
  On a driver not in the table the record has no `memoryGpuNotInResidentMB`, and
  `notInResidentAbsent` says so.
- The counters do not include the same things, so the summary has the counter's
  name before the two numbers (`gpu_mem_counter`, `gpu_mem_peak_mb`,
  `gpu_mem_not_resident_mb`), and a table that shows one shows the name beside
  it. No table does yet.
- A launch with two iterations gives both records the launch's figures.
- On a lab phone the same switch works: with `BENCH_GPU_MEMORY=1` at the start of
  a run, `android/ddp/ddp_cell.sh` reads the GPU rows the same way.

## Conditions pinned per run

- Cores and threads: what the bench itself sets for an engine stands in one file,
  `android/bench/phone_settings.py`, by engine and phone, never by model or task.
  llama.cpp and ExecuTorch get 4 threads, the number their makers name for phones (ExecuTorch another count on a phone where
  that won in turns: `android/phone-settings.json`; 8 on the Galaxy S26);
  LiteRT-LM (4) and ONNX Runtime (half the cores) keep their own. No core mask, except
  `taskset f0` on the Pixel 8a (its four middle cores, the mask LiteRT-LM's build guide
  names for benchmarks on Android). Use that mask for engines that leave placement to Android.
  On Google's Tensor chips LiteRT-LM sets its own cores, so it gets no mask there.
  The launch mask is in
  `conditions.cpuAffinity`. The sampler also reads the engine's
  `Cpus_allowed_list` during the run and the record keeps the last read in
  `conditions.cpusAllowedList` (since 2026-10-07; for a two-launch llama-bench
  run the union of its two launches' CPUs).
- llama.cpp on the CPU, which file: a release has two Android files, a plain one and one
  for Snapdragon phones. `android/phone-settings.json` has a line a phone that says which
  of them its CPU rows run, the anchor row too, and with which `ubatch=`. The Galaxy S26
  (SM-S942Q) runs the Snapdragon file on the CPU (`-ngl 0 --device none`). The second round reversed the build order.
  The Snapdragon build read both 1K prompts faster than the plain file (Qwen3 0.6B and Gemma 4 E2B).
  The size of any reply gain is uncertain. See settings A and C in the [S26 CPU trial](../results/trials/2026-12-23-llama.cpp-files-s26-cpu/).
  Pixel 8a and Pixel 11 Pro also use that build. Their OpenCL library lies in
  `/vendor/lib64`, so this folder stands behind the file's own in `LD_LIBRARY_PATH`. A phone
  without a line runs the plain file. The record names the file (`engineVersion`,
  `conditions.engineBuild`). An explicit `ubatch=` selects the plain file. An explicit `engine-build=` stands
  unless it names the release in `beside=`. That release uses the phone’s file type, except for local `own-` builds.
- llama.cpp on the CPU uses a default microbatch of 512 tokens. An explicit `ubatch=60` selects
  the plain build and passes `-ub 60`. The record stores the value in `conditions.ubatch`.
- llama.cpp on the GPU supports OpenCL on-chip attention from b13642. On-chip means memory inside the GPU.
  To enable it by `ro.product.model`, add `"Phone model": {"from": "b13642"}` under
  `"llama.cpp on the GPU"` in `android/phone-settings.json`. Both the pinned row and a
  `beside=` row use the same phone setting whenever their own releases qualify.
  The engine defaults to off. In a trial, `set=onchip:1` enables it and `set=onchip:0`
  turns it off even if the phone setting enables it. Both trial values enable cache diagnostics.
  `conditions.engineSettings.GGML_OPENCL_FA_GMEM` records what the bench requested.
  `conditions.openclFaGmem` lists the programs reported by the engine. With the switch on,
  every launch needs a program in its log, including each of the two llama-bench launches.
  A failed build cancels a compilation notice for that program. With the switch explicitly off,
  a reported on-chip program also disqualifies the launch. The first text launch for each
  setting prepares the cache. The lab runner refuses rows with `set=onchip:`. Its other rows
  run without on-chip attention.
- Thermal: `dumpsys thermalservice` status int; 0 → `"nominal"` so the repo's
  nominal gate works unchanged; the raw int rides along in
  `conditions.thermalRawStatus`. Gate: wait for status 0 up to `THERMAL_WAIT`
  (default 600 s), run anyway after timeout and record it (`THERMAL_GATE.txt`).
  A row with `battery-max=<C>` (the long inputs of `matrices/dashboard-longinput-v1-android-*.cells`, at 36) also
  waits for the battery: each launch, both of a llama-bench run too, starts at that many °C or less. After 15
  minutes the row is left out of the session, and `SKIPPED.txt` says why and how many of its runs were made. Its
  records carry `batteryMaxC` and the battery's temperature before and after. 36 °C is the limit of
  `android/scripts/executorch_smoke_s26.sh`; the 15 minutes are chosen, not measured.
- CPU frequency cap (cpu-cap-rule, `fairness-rules.md` §13): status 0 does not mean
  the clock is free. Before each CPU launch `run_cell.py` waits up to
  20 minutes for every cpufreq policy's `scaling_max_freq` to be back at 95 % of its
  `cpuinfo_max_freq` or more, the start an order between two numbers asks for
  (`cpu-capped-at-start` and a `THERMAL_GATE.txt` line when it is not;
  `conditions.clockWait` says how long it waited). An anchor row waits 4 minutes at most, a
  GPU or NPU launch 5 (`CPUCAP_WAIT`) for the whole of the maximum;
  during the launch the sampler reads every policy's `scaling_max_freq` with the RSS, the
  record keeps each policy's lowest read (`conditions.cpuMaxFreqMHz`, min / hw / cpus in
  MHz; for a two-launch llama-bench run the lower of its two launches, each launch's own
  reads in `conditions.launches`), and a run during which a policy of the engine's CPUs sat
  below its hardware maximum is flagged `cpu-capped`. A flagged CPU run passes the cap check if it started at 95 % of the hardware maximum or higher, or if its largest fall was at most 15 % (summary `cpu_cap_drop_pct`, limit `render_leaderboard.CPU_CAP_MAX_DROP_PCT`). On a long-input
  task (a fixed input of 1,024 tokens or more; a `native-benchmark-*` run only from the engine
  release on that `methodology/fairness-rules.md` §13 names) and on the NPU and GPU arms it pools at any fall, marked with
  the largest. A cell that has only runs past the line shows their middle with a note, in no order.
- The sampler reads busy time from `/proc/stat` and subtracts the engine and GPU driver.
  `conditions.besideCores` gives the average number of cores other programs used during
  the pass or launch (`besideOver`). If the samples cover only part of a pass, `besideOver`
  gives that part as `[from, to]` in seconds since the pass began. Without any overlap the
  launch readings stand. `besideEngineCores` counts only cores the engine could use.
  Missing readings say nothing about how quiet the phone was. The phone compares process lists
  before and after the launch. It reports the busiest programs, calling apps “another app”
  and marking the runner's helpers “bench”. The lists stay on the phone.
- `conditions.gpuState` gives the GPU clock limit and heat level before launch, temperatures
  before and after, and time at each clock where available. Counters that include idle time
  give no mean clock.
- For LiteRT-LM, `conditions.gpuPrograms` counts graphs compiled or read from cache.
  The summary uses `mem_state` for this and reads older launches from their logs.
  A note names mixed starts. The order stays the same.
- Battery level/state from `dumpsys battery` (disclose-hw-state).
- Screen: benches run with USB attached. The screen state is read from the
  phone before every launch (`dumpsys power`, `mWakefulness`) and stamped in
  `conditions.screen`: `on-usb` when `Awake`, otherwise
  `off-usb (mWakefulness=…)`, with `conditions.screenSource: "measured"` (a
  long-context sitting stamps its own per-round read instead, `"env"`) and
  the "Stay awake" setting beside it (`conditions.stayOnWhilePluggedIn`). On
  and off are both admissible for the speed cells (the display is not used);
  the anchor decides the session. Until 2026-09-26 `run_cell.py`,
  `endurance_cell.py` and the former `run_profile.py` wrote a fixed `on-usb` outside
  sitting mode — not a reading. Energy cells will run unplugged by hand;
  speed cells accept the USB-attached state exactly like the iPhone
  plugged-speed protocol.
- Sampler: each maker's own setting. LiteRT-LM gets no flag and takes what the
  model file says → `conditions.sampler: "engine-default"`; llama.cpp gets
  `--temp 0 --top-p 1`, as it always has, and takes the rest from the GGUF
  file. `BENCH_SAMPLER_TOP_1=1` makes both take the single most likely token
  and do no other work for it (`--sampler_top_k=1` from LiteRT-LM v0.19.0;
  `--temp 0 --top-k 1 --repeat-penalty 1.0`), to measure what it is worth.
- Context of the short chat: 2,048 tokens for both engines in the two-pass
  form (4,096 before: LiteRT-LM's own, and this runner's for llama.cpp).
- Decode span: **up to v0.19.0, `litert_lm_main` ignored `--max_output_tokens`** — the driver passed the 128-token task
  budget but the engine ran to its own stop. Check the recorded token counts before comparing it with llama-cli, which honors `-n 128`. From v0.21.0 LiteRT-LM short chats stop at
  128 tokens too.
- Prompts: byte-identical to the Swift tasks via committed `prompts/text/*.txt`
  (`scripts/gen_task_prompts.py`).

## Quality axis

No on-device GSM8K in v1. Quality is a property of (artifact, runtime
numerics); the Mac instrument measures each checkpoint once, and Android rows
link by artifact `sha256` recorded per run. **Caveat that must travel with any
quality claim**: the Mac yardstick exercises macOS kernels, not Mali/Tensor
kernels — cross-device numerical parity is assumed, not verified. Phase-2
mitigation: a 25-question on-device spot check through
`--input_prompt_file` to test the assumption cheaply.

## Session discipline

Anchors first, payload interleaved per round (interleave-arms), ≥120 s
cooldown — between cells AND between the runs inside a multi-run cell
(`run_cell.py --cooldown`, passed by the campaign runner). A row with a longer
`cooldown=` keeps it there too, and before a gate re-run. Publish every
round. Two versions are called slower or faster only from one session
(`./bench digest`), same as Apple.

Capture gate (mac/iPhone parity, `scripts/cell_gate.py`): every completed
cell is judged; HOT / DEAD / COLLAPSE / SPREAD renames its records in raw
(`*.json.attempt1`) and re-runs the cell ONCE after `GATE_COOLDOWN`
(default 180 s) — anchors immediately (a contended anchor refuses the whole
session), payload cells after their last
round. The retry is a consecutive block, disclosed in
`session_provenance.txt` because it deviates from per-round interleaving.
All launches of such a night count together, the first ones and the repeated
ones (since 2026-12-24; before, the repeated ones stood alone, and that showed the
better half: a run is not dropped for being slow). The number says how many of
its launches are repeats. `made_again` in `device-runs.csv` says "first" or
"again" (`build_summary.made_again`: the ending and the runner's note have to be
there both, so a record set aside by hand stays out). Whether two rows took turns is
asked of the first launches alone. A launch that began under a lowered clock limit
(more than 5 % down) does not count where another one of the night began free
(`began-hot`). A row that was set aside and never made again (`gate deferred`) stays out.
A flagged retry stands with a `FLAGGED.txt` note; SHORT never retries
(failed-runs-stay). The whole path runs device-free in CI:
`android/bench/selftest.py` (fake adb, scripted engine output, real gate).

Text check (text-check-rule, `methodology/fairness-rules.md` §12): every
context-prompt launch — a LiteRT-LM prompt task with `context-tokens=`,
`litert_lm_advanced_main --num_iterations=2` — has its decoded text checked by
default since 2026-10-06 (`BENCH_TEXT_CHECK=0` turns it off; before, only the
sittings that set `BENCH_TEXT_CHECK=1` were checked, so the weekly job's 1024
cells were not). `run_cell.py` cuts each iteration's reply from the console at
the turn boundary, stores it beside the record (`*.decoded.txt`, sha256 in
`conditions.textOutputSHA256`) and screens it with `parsers.text_integrity`
(empty or degenerate, off the task's subject, repetition loop); the verdict is
`conditions.textCheck`, its flags join `protocolFlags`. A FAIL launch keeps
both records, the text and the log, is listed in `FAILURES.txt`, and never
triggers the gate's re-run (a re-run reproduces it); `build_summary.py` writes
the verdict as `text_check` and `render_leaderboard.arm_row` keeps FAIL runs
out of every number. The two-pass launches store the reply of each pass and check both. In the form of one pass a launch,
LiteRT-LM's short chats and llama-cli on the GPU and the NPU are checked in the same way. llama-cli on the CPU stores no
decoded text and is not checked, nor were LiteRT-LM's short chats before v0.21.0; for those `scripts/session_check.py`
reads the reply out of the log.
