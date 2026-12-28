# Memory methodology

## The program's memory and the GPU's: two numbers

The week's page (`./bench page`) shows the most memory the program held. For a run on a GPU it says beside it what the GPU held for the
program. The two are never added: the first can already have a part of the second, or all of it, and they are not read at the same
moment.

| Where | The program's number | Is what the GPU holds in it? |
|---|---|---|
| Android, Mali (Pixel 8a) | the most resident memory (`VmHWM`) | the sampler counts driver allocations as resident, except for shared buffers (dma-bufs) |
| Android, PowerVR (Pixel 11 Pro) | the same | the sampler assumes no overlap |
| Android, Adreno (Galaxy S26) | the same | only the pages the CPU wrote |
| Mac and iPhone, MLX | `phys_footprint` | yes: MLX keeps the weights in memory it allocates |
| Mac and iPhone, llama.cpp and LiteRT-LM | the same | not the weights, which the GPU reads from a mapped file (llama.cpp: the model file; LiteRT-LM: its weight cache) |

On Android the page also says how much of the GPU's part was in the program's number already. That share is read while the launch
stands still, not at the peak, which as a rule is in the load.

"GPU not measured" on the page means that no run read it. On Android a run reads it only with `BENCH_GPU_MEMORY=1`: what the reads cost
in speed is not measured yet (`android.md`, "GPU memory and VmRSS"). No order between runtimes is made of memory numbers.

iOS will jetsam an app that uses too much memory. For LLM runtimes this is the dominant failure mode after thermal throttling.

## Sampling

We read **`phys_footprint`** via the Mach `task_info` `TASK_VM_INFO` call — the
byte count iOS charges the process and the exact value **jetsam** uses to decide
what to kill (dirty + compressed + IOKit-attributed memory):

```swift
var info = task_vm_info_data_t()
var count = mach_msg_type_number_t(MemoryLayout<task_vm_info_data_t>.size / MemoryLayout<integer_t>.size)
let result = withUnsafeMutablePointer(to: &info) {
    $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
        task_info(mach_task_self_, task_flavor_t(TASK_VM_INFO), $0, &count)
    }
}
// info.phys_footprint  (bytes)
```

Sampled every 100 ms on a background queue during a run. Runs captured before
2026-06 used `mach_task_basic_info.resident_size` (RSS); `phys_footprint` is
typically **higher** because RSS omits compressed pages, so numbers across the
two eras are not byte-identical — re-measure a device to compare on one basis.
`MemoryMonitor.residentMB()` is still available for the RSS reference.

On a Mac, a child process samples `phys_footprint` for `mlx-lm` and `mlx-vlm` with `proc_pid_rusage` every 100 ms
from the prompt to the last token, reporting the median and peak for each pass and the peak since launch in MiB.

## Reported values

- `baseline_mb` — before the model is loaded
- `after_load_mb` — once the runtime reports model ready
- `peak_during_prefill_mb` — peak during prompt processing (not recorded separately:
  the sampler's window behind `peak_during_decode_mb` covers prefill too — "Peak memory")
- `peak_during_decode_mb` — peak during generation
- `after_generation_mb` — sampled 200 ms after generation completes
- `after_unload_mb` — only when the runtime exposes an unload API

The interesting deltas:

- `after_load_mb - baseline_mb` ≈ model + runtime overhead
- `peak_during_decode_mb - after_load_mb` ≈ KV cache + transient buffers
- `after_generation_mb - after_load_mb` ≈ steady-state cost of an idle loaded model

What an Android peak is made of: `conditions.memoryParts` (from 2026-12-24 on) has
VmRSS's three parts, RssAnon, RssFile and RssShmem, at the highest read (`atPeak`)
and at the middle one between the end of the load and the last token (`steady`), and
when the peak came (`peakSeconds`, `peakDuring`: load, prompt, reply). The kernel's
peak counts from the start of the process, so a short hill in the load is in it: the
peak alone does not say what a running engine holds. On a GPU, RssFile is
more than the model's file ([android.md](android.md) "GPU memory and VmRSS"). No
number is made from these fields.

## Over time

`./bench memory <record>` prints one run's memory with the load, the prompt and the reply apart, where the record holds that:
[memory-of-one-run.md](../docs/memory-of-one-run.md).

## The number in the tables

One state, one window, no order between two runtimes (since 2026-12-24):

- The peak is what a device has to have. The table that
  `scripts/render_dashboard.py` writes shows both, the steady number as "mem MB" and the peak as "mem peak MB". A row without a
  steady number shows a dash there.
- A change of a row against its own past is better read from the steady number, which moves less by itself. Only where a row
  has none, a peak is held against a peak. Two numbers that were read in two ways are never held against each other
  (`render_leaderboard.memory_number` chooses in this way). `./bench page`, `./bench digest` and `scripts/regression_watch.py`
  still judge every change by the peak.
- The steady number of a row is the middle of the reads between the end of the load and the last token. The load is left out.
- The peak keeps a name of its own ("mem peak MB"). On the Mac and the iPhone each pass records its own highest value after
  the load, and the cell shows the middle of them. LiteRT-LM's 1,024 / 256 rows there without the harness stamp
  `+litert-one-engine` are the exception: every pass opened an engine of its own, so a load is in each value. On Android it is
  the highest value since the process started, load included. The highest value since the start belongs beside it on every
  platform: a load can need twice as much.
- The steady number comes from launches that found the engine's file cache ready. A launch that builds the cache needs more.
- On an Android GPU a version is held against the one before it only between launches in the same state: every GPU program
  compiled in the launch, or every one taken from the cache. How far one and the same version moves by itself is counted from
  the records, for each device, engine and state of the cache (`scripts/memory_moves.py`). A change has a word only with two
  sessions or more on each side, and when the nearest two numbers of the two sides lie further apart than that line, never
  under 5 %. Where fewer than 20 pairs of sessions have been counted for an engine on a kind of device, the line is 10 % and
  the change stands in grey. Where the line would be over 25 %, nothing is said.
- The counter is named beside the number, and no runtime is called better by it. Each engine keeps its weights in another
  place (a mapped file, a copy of its own, memory that only the GPU sees), and the counters do not count the same things. The
  next sections say which counter sees what.
- On the Galaxy S26 the file part of a GPU launch (`RssFile`) also holds the GPU pages that the CPU has written
  ([android.md](android.md), "GPU memory and VmRSS").

Not yet:

- No tool of this repository asks `scripts/memory_moves.py` for its line, or `memory_number` for its number.
- The table that `scripts/render_leaderboard.py` writes shows one number, and it is the steady one ("mem MB").
- LiteRT-LM's GPU rows of the text tasks on the Mac from 2026-12-20 to 2026-12-23 come from launches that built the cache
  again. The paragraph on them in
  "Peak memory" gives the numbers.
- Windows records hold a peak and no steady number.
- The highest value since the start is a column of `results/summary/device-runs.csv` (`mem_peak_since_start_mb`), and no
  table of ours shows it.

## Peak memory

What the week's page says of the GPU's memory, beside this number, is in the first section above.

The high-water fields, per writer, and the `results/summary/device-runs.csv`
columns they feed (2026-10-06). Every MB here is MiB (bytes / 2^20) except uzu's.

| writer | record field → summary column | instrument | window |
|---|---|---|---|
| Apple `BenchmarkRunner` (iOS app, Mac yardstick) | `memoryPeakDuringDecodeMB` → `mem_footprint_peak_mb` | `phys_footprint`, every 100 ms (`MemorySampler`) | from right after the model load (`memoryAfterLoadMB`) to the end of generation: prefill and decode, every call of a sustained task; load outside. The field's name says decode; its window is the whole generation |
| Apple `BenchmarkRunner` | `memoryPeakResidentMB` → `mem_resident_peak_mb` | `resident_size`, the same ticks | the same window. Mapped weight pages fault in and out, so this peak is page-cache noise (66–281 % run to run on 2026-07-26 while the footprint held ~1 %, `MemorySampler`) — read the footprint peak |
| Android `android/bench/run_cell.py` | `memoryPeakResidentMB` → `mem_resident_peak_mb` | VmHWM of `/proc/<engine pid>/status`, the largest read, kB / 1024 | reads every 0.5 s from 1 s after launch until the engine exits; VmHWM is the kernel's high-water mark since process start, so load, prefill and decode are inside. `provenance.rssBasis` says so per record. The VmRSS median beside it (`memoryMedianResidentMB`) has the same window; the summary does not take it ("The middle value on Android" below). Whether a GPU arm's device memory is in VmRSS depends on the GPU (methodology `android.md`, "GPU memory and VmRSS") |
| Android `android/bench/run_cell.py` and `android/ddp`, GPU launches with `BENCH_GPU_MEMORY=1` (since 2026-12-23) | `memoryPeakGpuMB` → `gpu_mem_peak_mb`, `memoryGpuNotInResidentMB` → `gpu_mem_not_resident_mb`, behind `gpu_mem_counter` | the GPU driver's figure for the engine's process, by driver (methodology `android.md`, "GPU memory and VmRSS") | the same loop; read when the process's VmSize has moved and once more when it is quiet |
| other Android drivers (endurance, ASR, TTS, VL, the APK lane) | `memoryPeakResidentMB` → `mem_resident_peak_mb` | VmHWM | each driver's doc |
| ExecuTorch, and LiteRT-LM's own command line, on a Mac (`scripts/executorch_mac.py`, `scripts/import_litert_cli.py`) | `memoryPeakResidentMB` → `mem_resident_peak_mb` | the largest resident set size of the process (`ru_maxrss`, `/usr/bin/time -l`), bytes / 2^20 | the whole launch, load included; no median. Memory that only the GPU touches is not in it, so ExecuTorch's MLX rows leave out their work memory |
| ONNX Runtime GenAI on a Mac (`scripts/ortgenai_mac.py`) | `memoryPeakDuringDecodeMB` → `mem_footprint_peak_mb` | `phys_footprint`, every 100 ms | from the creation of the run's generator to its last token; load outside |
| Windows (`scripts/run_windows_matrix.py`) | `memoryPeakResidentMB` → `mem_resident_peak_mb` | `PeakWorkingSet64` of the engine process, read every 0.5 s | the whole launch, load included; an NVIDIA card's memory is not in it |
| uzu (`scripts/uzu_mac.py`) | `memoryPeakResidentMB` → `mem_resident_peak_mb` | `RUSAGE_CHILDREN.ru_maxrss`, decimal MB (bytes / 1e6) | includes model load (`docs/uzu-arm-v1.md`) |

Which rows have a peak: every `BenchmarkRunner` row in the repo carries both Apple
fields. `run_cell.py` read VmHWM only under `BENCH_STRICT_SMOKE=1` until
2026-10-06, so its earlier rows carry a peak only from those sittings (the
long-context S26 ladder); the Android short-chat rows before that date have none,
and none is reconstructed from them. Runs from 2026-10-06 on read it on every launch.

**Memory that is compared with nothing** (`mem_apart`, 2026-12-23): the number stays and says why, and no table,
no comparison of versions and no check against another sheet reads an order from it. There are two reasons:

- **"new engine in each run".** In the tests of a set length (1,024 / 256 and longer) on the iPhones and the Mac,
  LiteRT-LM's `benchmark()` opened an engine for every run of a launch, and the runs that count are the later ones.
  They often hold less than the first: in the stored 1,024 / 256 launches on the GPU the first run held more than the
  later ones in 27 of 27 launches on the iPhone 17 Pro (1.02 to 2.72 times, middle 1.21), in 22 of 24 on the iPhone 18
  Pro and in 41 of 49 on the Mac (counted on 2026-12-23). MLX and llama.cpp load once, and their first and later runs agree (middle 1.00 to
  1.02). The first run cannot take their place: some first readings are far too low (down to a hundredth of the later
  ones). The peak of these runs holds a load, that of MLX and llama.cpp does not. Runs that all used one engine (stamp
  `+litert-one-engine`) and the command line (a process for every run) have no such mark.
- **"weight cache built in this launch".** From 2026-12-19, 10:22 UTC, on (the first launch after that was at 15:16),
  `scripts/bench_matrix_mac.sh` (`drop_big_caches`) deleted LiteRT-LM's GPU weight cache after every launch, so each
  launch built it again while it loaded. Speed is not touched, but the memory of the launch can be higher. The same
  file on v0.21.0, cache kept against built: LFM3 1.7B +38 % and +35 % (short chat, 1K text; the total with GPU memory
  +73 % and +71 %), Qwen3.5 0.8B +25 % and +22 % (+53 % and +49 %), Qwen3 0.6B in the short chat +14 % (+38 %). Other
  models have no launch with the cache kept on v0.21.0. A launch whose record says that it found the cache
  (`metrics.firstEver` false) has no such mark. Launches before that time built it too where none was there. Since
  2026-11-25 the Mac's records show it: the file pages mapped into the process (`mem_external_median_mb`) come to more
  than a third of the file after a build, and to at most 27 % of it with the cache. Two sessions before that time did,
  and they have the mark: `2026-12-19-dashboard-v1-m4max-updates-mac` (all but one file) and
  `2026-12-03-m4max-protocol-mac`. Launches before 2026-11-25 have no such reading; of one session its load time tells
  it (Gemma 4 E2B, 2026-11-23, below). On any other device the mark stands where every launch of a LiteRT-LM cell says
  that it built the cache (`cell_row`).

**When a tool may say "more" or "less"** (2026-12-24). A table that shows one number shows the peak and names it so: it is what a
device has to have. A change against the row's own past is judged by the steady value (`mem_way` = `middle`), which moves less by itself, and
only where a row has none (Windows until its runner writes one, an engine's own command line) by the peak:
`render_leaderboard.memory_number` chooses, and two numbers read in two ways are never held against each other. On a phone's GPU a
launch that finds its compiled GPU programs holds another amount than one that compiles them (`mem_state`), so these are not compared
either. And the same version can move by itself. `scripts/memory_moves.py` counts from the records how far: two sessions against two
others of one version, in every way. `limit()` gives the line from which on a change has a word, never under 5 %: the least at which the test is
silent on every version of that model on that device, or, where no version has four sessions, the line of the same engine on the same kind of
device. `moved()` is the test: two sessions or more on each side, and the nearest two numbers of the two sides more than the line apart. Where the
line would be over 25 %, nothing is said ([scripts/data/memory_moves.json](../scripts/data/memory_moves.json)). A place with fewer than 20 pairs of
one version has no line of its own yet: `line_for()` gives 10 % there and says that it was not counted, and such a change stands in grey. `said()` answers the narrower
question whether the test has ever spoken at 5 % there.

Aggregation: `render_leaderboard.arm_row` gives `mem`, the steady value, = the median
over the runs behind the headline speed (on a Mac and an iPhone the passes after the
first), of each run's footprint median, else its resident median. A first pass can hold
another amount than the later ones, so the two are never pooled. Where the counted runs
have no value the cell is empty and says so (`mem_left_out`), and no other run stands in.
`mem_peak` = the median over the same runs, of each run's footprint peak, else its resident
peak, and `mem_peak_n` = their number; empty with the reason (`mem_peak_left_out`) where only other runs have
one. Both come from one list, the counted runs that hold both: in every run the peak is at least the steady
value, so a cell's peak is never below its steady value. A counted run that lacks one of the two is out of
both, and `mem_left_out` says how many are. Where no counted run holds both (Android before 2026-10-06 has no peak),
the steady value stands alone. Until 2026-12-23 both medians ran over all the session's runs, first
passes included. The table that
`scripts/render_dashboard.py` writes shows it as "mem peak MB". What it is, by platform:

- **Mac and iPhone:** the highest value inside the counted runs, the middle of them. Loading is not in it,
  except in LiteRT-LM's 1,024 / 256 rows, where every run opened an engine of its own.
- **ExecuTorch, uzu and the LiteRT-LM command line on the Mac, Android, Windows:** the highest value since the
  process started, loading included; the middle of the launches behind the speed.
- **Linux:** no memory is read.

**The highest value since the start** (`mem_peak_since_start_mb`, 2026-12-23) stands beside it as a field of its
own, because the start can need more than the later runs do: LiteRT-LM with Granite 4.0 H 1B on the
iPhone 17 Pro (2026-10-20) shows 1,374 MiB, and the launch needed 2,849. Its first run held 2,718 in the middle
of its samples, the later ones about 1,300, so this was not a short peak while loading. Per launch it is the
highest value of all its runs, per cell the middle of the launches that a counted run comes from. It is empty where no
record holds it: the app on the Mac and the iPhone starts to read after the load, so its rows of MLX and
llama.cpp and its text rows do not say what loading needed. An empty field is no sign of a small need. A
high-water mark says how much, not when.

**The middle value on Android** (`mem_resident_median_mb`, 2026-12-23). `run_cell.py` stores the
middle of all its VmRSS reads, from 1 s after the launch to the exit. In a short run most of them
fall into the load (Galaxy S26, Qwen3-0.6B, short chat, LiteRT-LM on the CPU: 301, 436, 1,064,
1,455 and 1,456 MiB, so the record says 1,064 for a model that holds 1,455), and some launches
stay for a minute after the last token. The summary therefore takes the middle of the reads
between the end of the load and the last token, for every engine by one rule, from the run's
stored log (`android/bench/parsers.py`, `rss_after_load_mb`). LiteRT-LM, ONNX Runtime GenAI and
ExecuTorch print when the load ends. llama.cpp does not: there the window is the last seconds of
the launch, as many as its reply took, and its prompt too where the record counts the prompt's
tokens (most of llama.cpp's do not). No record is changed.

A footprint peak does not compare across runtimes, even on one platform: each
runtime keeps its weights in a different place. MLX allocates them, so they are
in the footprint; llama.cpp and LiteRT-LM map them from a file (the GGUF,
LiteRT-LM's weight cache), so they sit in the page table or in memory the GPU
wraps, outside the footprint. Across runtimes on macOS, read the total of the
next section. The Apple and Android windows differ as well, so no peak compares
across platforms.

**The memory of LiteRT-LM's GPU runs on the Mac reads high in rows from 2026-12-19, 15:00 UTC, to 2026-12-23.** In that time the
Mac runner deleted the GPU weight cache after every launch, so every launch built it again, and with most files that takes more
memory. Now one launch that is not recorded builds it for all launches of a row. With v0.21.0, in MB (footprint, then the total of the next section):

| file, task | cache kept | cache built again |
|---|---|---|
| LFM3 1.7B `mixed_int4_gpu_ekv2048`, short chat | 715 to 718; 2,147 to 2,150 | 990; 3,712 |
| the same, 1K text | 774 to 792; 2,206 to 2,225 | 1,048; 3,770 |
| Qwen3.5 0.8B `mixed48_h1024`, short chat | 569 to 576; 1,086 to 1,092 | 721; 1,666 |
| the same, 1K text | 642 to 651; 1,159 to 1,168 | 786; 1,730 |
| Qwen3 0.6B `dynamic_wi4b32_afp32`, short chat | 582 to 618; 961 to 996 | 676; 1,339 |

The other files have no v0.21.0 run with the cache kept. An older release shows the same: Gemma 4 E2B with v0.19.0 peaked at
1,063 MB on the 1K text when the cache was built (2026-11-23, load 2.7 s) and at 822 MB with the cache kept (2026-11-25, load
0.5 s); Gemma 4 E4B stayed the same. So compare the memory of two versions only when both built the cache or both had it.
Speed is not touched.

## Three places and a total (Apple, 2026-11-14)

macOS only: on iOS the sampler reads `phys_footprint` and `resident_size` as before, now from
one `task_info(TASK_VM_INFO)` call, and the records carry none of the fields below.

A run's memory can sit in three places, and which ones depends on the runtime:

| place | what is in it | read from |
|---|---|---|
| 1. `phys_footprint` | anonymous memory the CPU has touched, in RAM or compressed, and the Metal buffers a runtime allocates (MLX keeps its weights there) | `task_info(TASK_VM_INFO)` |
| 2. mapped file pages in the page table (`external`) | a mapped model or weight cache the CPU has read (llama.cpp's GGUF, LiteRT-LM's CPU weight cache) | the same call |
| 3. memory the GPU wraps without a copy | a mapped model file or anonymous memory handed to the GPU with `newBufferWithBytesNoCopy` (LiteRT-LM's GPU weight cache; llama.cpp's GGUF, KV cache and compute buffers) | the pages in RAM of the VM objects behind the regions that look wrapped by the GPU (full VM region query; see below) |

Place 3 overlaps the other two wherever the CPU has touched wrapped memory too.
Measured on an Apple M4 Max under macOS 27 with test buffers:

- a file mapped shared (`MAP_SHARED`, as llama.cpp maps its GGUF): the pages
  the CPU has read stay in the page table, so they are in places 2 and 3;
- anonymous memory the runtime allocates and wraps (llama.cpp's KV cache and
  compute buffers on Apple silicon): the pages the CPU has touched are in places
  1 and 3;
- a file mapped private: at the GPU's first read its pages leave the page table
  for an anonymous VM object the GPU shares; the pages the CPU touches after
  that are in places 1 and 3;
- pages only the GPU has touched are in place 3 alone.

The total counts each page once:

    total = place 1 + place 2 + place 3 - overlap(2, 3) - overlap(1, 3)

Both overlaps are measured, not assumed: they are the wrapped regions' pages in
the page table (for these regions the region query answers from the page table
in footprint mode, `vm.self_region_footprint`). So the total adds, beyond
`phys_footprint` and
`external`, the wrapped pages outside the page table
(`wrappedGPUOnlyMB`).

A wrap shows in the VM region query: a shared file mapping's VM object gains a
reference (a third with one buffer), and the
region turns "true shared" at the GPU's first read; anonymous memory turns true
shared with a second reference; a private file mapping's top VM object turns
anonymous and true shared at the GPU's first read.
`MemoryMonitor.measureOverlap` finds those
regions and walks their pages. A runtime may wrap only part of a mapping:
llama.cpp leaves the tensors the CPU computes out of its GPU buffers but maps the
whole GGUF. So
place 3 alone is not what the GPU holds: for llama.cpp it counts the whole GGUF's
VM object.
File pages of a wrapped region that stay cached in RAM, outside
the page table and outside the wrapped part, count in the total. Memory the GPU
does not wrap can look wrapped too, and its pages outside the page table count
in the total too.
A file mapped shared
by plain mappings of other processes reads "shared", not "true shared", and is
left out. Confirming a wrapped private file mapping takes the full region query;
the sampler runs it only while Metal's figure beyond the ledger
(`mappedWeightsMB`, described below) exceeds the sizes of the regions already
found by 32 MiB, that is while the GPU holds memory not located yet.

The sampler measures at the start, again once `external`, `internal` or
Metal's figure beyond the ledger has moved by 16 MiB, or place 3 itself moved by
16 MiB at the last measurement (250 ms apart at least: a wrapped file the GPU
reads for the first time is paged in over seconds), and every 2 s while the process
has wrapped regions (the GPU touching a wrapped page moves none of those
counters). A measurement is one query per region of the process plus the page
walks, twice per wrapped region; the record carries the count and
the time (`memoryOverlapQueries`, `memoryOverlapQueryMS`). A sample between two
measurements uses the last one. A measurement that fails counts in
`memoryOverlapQueries` and in `memoryOverlapFailedQueries`, leaves the last
measurement in use the same way, and is tried again at the same pace.

`memoryAtTotalPeak` also carries Metal's own figure, `MTLDevice.currentAllocatedSize`,
as `metalAllocatedMB`, and the part of it beyond
the kernel ledger as `mappedWeightsMB`: the "Metal's figure beyond the ledger" the
sampler uses above. The ledger is the part of `phys_footprint` the kernel charges to
the GPU and the Neural Engine (`graphicsMB`, `neuralMB` and their compressed parts).
`mappedWeightsMB` is not place 3 (`wrappedResidentMB`): Metal's figure is the size of
what is allocated, whether or not its pages are in RAM, and place 3 counts the pages
in RAM. The ledger also holds graphics memory that is not in Metal's figure, which
lowers `mappedWeightsMB` (a record shows such memory where `graphicsMB`
exceeds `metalAllocatedMB`).

Record fields and `results/summary/device-runs.csv` columns, all over the window
of `memoryPeakDuringDecodeMB`, MiB, empty on records from an older binary (no
`memoryAccountingBasis`). That window starts
after the model load in `BenchmarkRunner`; in the yardstick's native paths it is
the whole native call, and LiteRT-LM's `benchmark()` creates its `Engine` inside it.

| record field | column |
|---|---|
| `memory{Median,Peak}TotalMB` | `mem_total_{median,peak}_mb` |
| `memory{Median,Peak}ExternalMB` | `mem_external_{median,peak}_mb` |
| `memoryAtTotalPeak.overlapMB` (both overlaps) | `mem_overlap_at_total_peak_mb` |

`memoryAtTotalPeak` holds the reading at the total's peak, every part in
MiB, so the parts add up to it: `hostAttributedMB` (`phys_footprint`) +
`externalMB` + `wrappedResidentMB` - `overlapExternalMB` -
`overlapFootprintMB` = `totalMB`. `memoryAccountingBasis` names this
definition (`apple-vm-wrapped-pages-v1`). The total is empty when the
measurement at the start fails, even if a later one succeeds. Which number
answers what: the total for "does it fit in RAM",
across runtimes; `phys_footprint` for "will iOS kill it" (jetsam charges the
footprint, not file-backed pages or pages only the GPU holds).

## `phys_footprint` vs `resident_size` vs `os_proc_available_memory()`

`resident_size` (RSS) omits compressed pages, so under memory pressure it
*under-reports* by hundreds of MB — it is **not** the number jetsam charges.
`os_proc_available_memory()` reports remaining headroom, but its semantics
shifted across iOS versions. `phys_footprint` is the stable, jetsam-relevant
figure and the one Instruments' "Memory" gauge shows, so that is what we report.

## Jetsam budget

The actual jetsam threshold depends on the device, foreground/background state, and what other apps are doing — Apple does not publish exact numbers. As a rule of thumb on a 6 GB iPhone:

- Foreground app, screen on: ~3 GB before jetsam risk
- Background app: ~200-500 MB

We do not enforce a budget in the benchmark. If a runtime gets jetsam'd, that is the result.

## Wired-memory ticket (MLX)

MLX Swift exposes `WiredMemoryTicket` for coordinating concurrent generations. We do **not** use it in the standalone benchmark, because the benchmark only runs one generation at a time. A separate "concurrent inference" task may be added later.
