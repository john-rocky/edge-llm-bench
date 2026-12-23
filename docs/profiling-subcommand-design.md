# Where a row's time goes: `./bench profile`

A row says how fast a model ran. This command runs the row again on the same kind of device and says where the time went:
one HTML page, prompt and decode apart, beside the speed without a profiler. It is for whoever makes a model file or an
engine and wants it faster. What the page can say depends on the device:

| the row ran on | per operation | per function |
|---|---|---|
| Android, LiteRT-LM (CPU, GPU) | yes | yes; inside the GPU library only addresses |
| Android, llama.cpp (CPU) | no | yes |
| Linux, llama.cpp | no | yes |
| Linux, LiteRT-LM | no | no, only per library |
| a Mac | no | not yet |

An Android row needs a phone on a USB cable and `adb`, or `--ddp <device>` for a phone of a device lab, with `gcloud` signed
in. The lab is billed to `--project` (default: `$BENCH_CLOUD_PROJECT`), and the files go through `--bucket` (default:
`$BENCH_CLOUD_BUCKET`, else `gs://<project>-devicerun`). The project `gcloud` is set to does not pay unasked. The engine build
of each side has to be in `android/bin/<version>/`; a fresh clone has none. When one is missing, the command prints the line
that gets it ([android/README.md](../android/README.md)).
A run that stops early leaves its folder under `results/raw/`. When a lab run was cut off on your side, `./bench profile --page
<folder>` still fetches what the lab measured; that session is paid for already. Otherwise delete the folder, or name another
with `--out`, before you run again. `--dry-run` needs the builds too. On an attached phone the model file stays in `/data/local/tmp/llmbench/models`, as
after every other command; the engines and their caches are removed. Only CPU rows on a lab phone have run from start to end
so far; the last table says how far each device is.

On Linux your user has to be allowed to record with `perf`, which many systems leave to root; `./bench doctor` says whether
it is.

**See one first, without a phone:** [`profile.html`](../results/raw/2026-12-23-profile-pixel-8a-litert-lm-cpu-gemma-4-e2b-it-litert-lm/profile.html) of Gemma 4 E2B on LiteRT-LM v0.19.0, on the CPU of a Pixel 8a. GitHub
shows the file as text; the first line brings the page here, to open in a browser. The README's clone leaves `results/raw/` out;
the other two lines fetch the whole run and make its page again.

```
curl -LO https://raw.githubusercontent.com/john-rocky/edge-llm-bench/main/results/raw/2026-12-23-profile-pixel-8a-litert-lm-cpu-gemma-4-e2b-it-litert-lm/profile.html
git sparse-checkout add '/results/raw/2026-12-23-profile-pixel-8a-litert-lm-cpu-gemma-4-e2b-it-litert-lm/'
./bench profile --page results/raw/2026-12-23-profile-pixel-8a-litert-lm-cpu-gemma-4-e2b-it-litert-lm
```

**Then a row of your own choice:**

```
./bench profile "Pixel 8a litert-lm-cpu litert-community/Qwen3-0.6B Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm long-context-1024-gen256" --beside llama.cpp
./bench profile results/raw/<campaign>/app-path-android/<record>.json --beside <runtime>
./bench profile <row> --ddp akita-35              # a phone of a device lab (billed; at most 15 device minutes)
./bench profile <a comparison's folder>           # the place where LiteRT-LM is furthest behind, beside the runtime ahead of it
./bench profile <row> --beside path/to/the/new.litertlm    # a repaired model file beside the row's own
./bench profile <file>.cells --campaign <name>    # its Android rows: LiteRT-LM, and llama.cpp on the CPU
./bench profile --page <folder>                   # the page again, from what an earlier run left
```

A row is a record file, or words of the row as `results/summary/device-runs.csv` has them. Words that fit no
row, or rows that differ, are answered with what to add. `--beside` takes an engine version, a runtime, a model file or another
row, and may be given again. A runtime is looked for in the record file's own folder first, where a comparison keeps both sides,
then in the table. The page of `./bench page` has the finished command under each number that can be profiled. `--dry-run` prints
what would run. Exit: 0 the page is complete, 1 something is missing in it (the page says what), 2 nothing to run, 3 another
driver is on the phone.

**From a slow number to its reason, and on to the next number.** Where LiteRT-LM is behind, the report of
[`./bench compare`](compare.md) has the finished `./bench profile` line above its last lines. On a Mac and an iPhone, which
`profile` does not run on yet, it names the guide for Instruments there. The profile ends with three lines: the
command that runs a changed model file beside the row's own on the same machine, where the row stands on the page of
`./bench page` or in its comparison, and by which day its next run is planned or how to measure it now. Its page has them under
"What comes next". The page is kept, so there the third one is the command that says it for today: `./bench profile --page <folder>`.

**`--beside` says where two sides spend their time, not which is faster.** Its parts come from one sampled launch a side. A
sentence on speed comes only from the launches without a profiler, and only where the rule of every table here allows an order
(`render_leaderboard.py`, `methodology/fairness-rules.md` same-state-rule). One launch a side never does; `--controls 2` (a
phone's CPU) or `--controls 3` (its GPU) runs more of them in turns.

## The row behind a number: `./bench where`

```
./bench where Qwen3-0.6B "Pixel 8a" litert-lm-cpu
```

It answers from this checkout alone, in under two seconds: no network, no phone, nothing is measured. The words name the model,
the device, the runtime, CPU or GPU, the task or the file, in any order; a record file works too. For each row that fits:

| line | what it says |
|---|---|
| Number | the speed as the page shows it, from how many runs, the day and the version, or why there is none |
| Records | the first record file behind it, and how many lie beside it. `Others`: in how many other sessions the row was measured |
| Page | section, table, line and column on the page that `./bench page` writes |
| Next | when the schedule measures the row again, with the list and the line that hold it (`ops/dashboard-v1/schedule.json`, `matrices/*.cells`). A row that no schedule runs says so: a person starts it |
| Now | the command that measures this one row |
| Why slow | the `./bench profile` line for the same row |

The numbers come from `results/summary/device-runs.csv`; after a run of your own, `python3 scripts/build_summary.py` brings it up to
date. A row that a list names and nobody has measured yet is found as well. Words that fit no row are answered with the nearest names.
`Next` is the plan: a night that is lost moves a row back. What each night did stands in `./bench night-report`, on the computer
that measures.

## What runs

Per side on Android: one launch to warm the caches (LiteRT-LM), the row's own command, the same under a sampling profiler, and
for LiteRT-LM twice with the engine's own timers (2 and 66 generated tokens). On Linux: the row's own command and the same under a
profiler. `profile.html` and `profile.json` hold the result,
`phone/` what the engines and profilers printed (the folder has this name on Linux too).

With `--ddp` the command says before it starts which lab phone, how many device minutes at most, which Cloud project and which
bucket it uses. Without a Cloud project it starts nothing.

**A launch with a profiler on is never a speed result.** The run is stored in a folder of its own, its record says
`conditions.profiling: true`, `scripts/build_summary.py` leaves such records out, and the page prints the speeds with and
without a profiler. On the Galaxy S26 (v0.16.0) the engine's timers more than halved the GPU's decode speed (26.0 against
59.8 tok/s, Qwen3 0.6B mixed_int4), so a GPU's operations are held against the launch without them.

## What each engine can say about its own time

| engine | per operation | what it leaves out |
|---|---|---|
| LiteRT-LM, CPU | `--enable_profiling`: a table by node type | Prompt and decode are in one table: the page takes them apart with two launches of different length. The buffer holds 512 × 1024 events; a launch that overflowed it (`Dropping ProfileBuffer event`) is not used. A YNNPACK partition is one row, without what is inside. With some models the engine reads prompt tokens once more after the answer, two or many. Their time is in the engine's table; the page takes it off and says so. |
| LiteRT-LM, GPU | the same flag: a row per kernel on Android (OpenCL) and with the Metal accelerator on a Mac | The WebGPU accelerator stops with `UNIMPLEMENTED: Profile is not implemented` (v0.16.0, v0.17.0). |
| llama.cpp | nothing on the CPU and with Metal | A Vulkan build has `GGML_VK_PERF_LOGGER=1`; OpenCL's timers are a build option. With `-lv 3` llama-cli prints how long prompt and decode took, which places them in the samples. |
| ExecuTorch | nothing: its event tracer is a build option | The runners are also stripped, so a sampler sees addresses. Not profiled. |

A sampler sees functions in every engine that keeps their names: `simpleperf` on Android (no root needed), `perf` on Linux
where `kernel.perf_event_paranoid` allows it, `sample` on a Mac.

| binary | function names |
|---|---|
| LiteRT-LM for Android, llama.cpp releases | yes |
| LiteRT-LM's Linux wheel, LiteRT's GPU accelerator libraries | no, addresses only |
| ExecuTorch runners (`-Wl,-s` in the example's CMake file) | no |

## How the parts are read

- **By function** is the time of one thread, the one that gives the answer: what it computed, what it waited for, and the
  time it was not running. The parts are shares of the time the engine itself measured for the same launch. The other
  threads have a table of their own: four threads that share a step are not four times its length.
- **By operation** is the engine's table. Sampling, copies and handing work to a delegate are in none of its rows; they are
  the row "between the operations", so that the parts add up. An operation's time holds everything that happens while it runs,
  waiting for the other threads and repacking too. By function those have lines of their own, so the two tables give the same
  kind of work different shares: 6.8 % and 16 % for the attention of the stored example.
- LiteRT-LM's prompt and decode are told apart by names on the stacks (`Tasks::Prefill`, `Tasks::Decode`). llama.cpp's
  stacks have none: its own two durations are laid back from its last computation.
- The page's notes say what is wrong or missing: samples the profiler's report left out, a launch that ran on another
  backend, a lowered clock, timers that cover less than 95 % of the time.

## A cells file

Each Android LiteRT-LM (CPU, GPU) and llama.cpp (CPU) row first runs as `./bench matrix` runs it, into
`<campaign>-android/app-path-android/`: an ordinary speed row, which is then profiled into `profiles/<row>/`.
`profiles/PROFILE.md` lists the pages; `SKIPPED.txt` and `FAILURES.txt` say what has none and why.
`--max-num-tokens A,B,C` runs each row at several context sizes, with the control runs in `profiles/controls-ctx<N>/` so that
they never pool in the summary. Sizes above 8192 need `--allow-large-context`: a GPU profile at 32,771 tokens rebooted a
Galaxy S26. Example: `matrices/profile-example-android.cells`.

## State of each route

| route | state |
|---|---|
| Android, device lab | has run from start to end on a lab Pixel 8a (CPU rows) |
| Android, attached phone, and a cells file | the same script on the phone; tested with a stand-in for `adb`, not yet on a phone |
| Mac | not yet: the command says so and starts nothing. It will use `sample`, not Instruments, whose recording goes on while its command is suspended: one wrote 10 GB. There is no table by operation: the Mac libraries print none |
| Linux | tested on stored profiler output, not yet end to end. Many systems let only root record with `perf`: `./bench doctor` and `--dry-run` say so and name the setting |
| iPhone | not covered; `skills/profile-litert-lm-system/SKILL.md` has the way by hand |

Pairs captured before 2026-12-23 are a control and a `--enable_profiling` twin
(`results/raw/2026-09-11-catalog-x13-s26-android/profiles/`, `results/raw/2026-09-12-profile-smoke-android/profiles/`,
`results/raw/2026-09-13-profile-smoke-mac/profiles/`). They have no page: `PROFILE.md` in each folder is their table, made by
`scripts/profile/profile_report.py <profiles folder>`.

Code: `scripts/why_slow/`. Tests: `python3 scripts/why_slow/test_why_slow.py` (no phone, no network).
