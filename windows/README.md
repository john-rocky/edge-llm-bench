# Windows benchmarks

Runs the `windows` rows of a cells file on a Windows PC reached over SSH, one fresh engine process per run, and
writes the same `schema/result.v1.json` records as benchmarks on the other platforms.

To compare one model on the PC you sit at, see [compare.md](../docs/compare.md#on-a-windows-pc).
That command and the weekly lists use the same [CPU weight cache rule](#googles-package) for the LiteRT-LM Python package.

| file | what it does |
|---|---|
| `scripts/run_windows_matrix.py` | plans the rows, verifies the pinned llama.cpp assets, writes the records from the host's logs |
| `scripts/windows_ssh_executor.py` | the SSH transport: stages the job, starts it detached, waits, pulls the logs |
| `windows/run_job.ps1` | the host side: runs the job, samples peak memory and the GPU, records the host's load before and after each run |
| `windows/build_litert_lm.ps1` | builds LiteRT-LM from a tag and stages it with its registry entry |
| `windows/engine-pins.json` | the registry: the llama.cpp release assets, the LiteRT-LM builds and its Python package |
| `windows/pc_state.ps1` | reads the PC for `.\bench.cmd compare`: what it is and how busy it is |
| `matrices/dashboard-windows-v1.cells` | the rows of the dashboard's Windows column |
| `windows/NOTES-v0.19.0.md` | what building and running v0.19.0 on one PC showed, with the numbers and logs |

TensorRT Edge-LLM has no row in this column; its build notes on Windows x64 are in
[tensorrt-edge-llm-windows-notes](https://github.com/john-rocky/tensorrt-edge-llm-windows-notes).

## Setup

The host needs an OpenSSH server whose default shell is Windows PowerShell (`DefaultShell` under
`HKLM:\SOFTWARE\OpenSSH`, set to `C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe`) and a key login from the
Mac: the executor calls `ssh <host>` for each step and waits for the job through one session it holds open until the
job ends. The session the server gives is session 0; Direct3D 12,
Vulkan and the Intel NPU all work from it, and a process started through WMI outlives the connection, which is how the
build and the job run. By default the job sets each engine process it starts to High QoS, the level Windows gives an
app in the foreground and in focus, so its runs are measured with Windows' power throttling off for the engine; what
the job did for each run is in its record (Run, `conditions.engineQos`; records from before `-EngineQos` lack the
key). The job runs from an SSH session while the PC's desktop is locked.

In the one measurement of an engine started from the desktop (2026-11-16,
[`results/raw/2026-11-16-windows-desktop-start`](../results/raw/2026-11-16-windows-desktop-start)), its medians lay
within 1 % of those of the same start with High QoS set (0.993 to 1.006 times, on cold and warm decode and cold and warm
prefill). A script in a console window in the foreground started the engine with the flags of Gemma 4 E2B's
`litert-lm-cpu` row: one warm-up run, then six runs with nothing set and six with High QoS set, in a mixed order.

Six more runs with nothing set, interleaved with those, went through the same chain as a job's engine (WMI, a
PowerShell, a hidden `cmd.exe`), called from that console in the desktop's session and not, as the job's is, from SSH's
session 0. Their medians were 0.978 to 0.994 times those of the runs with High QoS, so this measurement shows neither
what High QoS changes nor how a job's engine, started from session 0, runs without it. Windows' lock state was not read
during the measurement; each read of the foreground window, before and after every run, gave the script's console. An
engine a person starts by hand has not been measured.

For the build, the host needs what the build script's header lists: Visual Studio 2022 or its Build Tools with the C++
workload, Git for Windows with LFS, Python 3.13 for all users, Bazelisk, a JDK with `JAVA_HOME`, LongPathsEnabled, and an
elevated shell or Developer Mode for symlinks. `./bench doctor` does not check Windows hosts. The build script checks for MSVC,
Git Bash, Python 3.13 (`C:\Program Files\Python313`), `JAVA_HOME` and Bazelisk before anything else and stops at the
first one missing, with `ERROR: <what>` as the log's last line; Git LFS, LongPathsEnabled and the symlink right are not
among those checks. They read on the host as:

```powershell
git lfs version
(Get-ItemProperty HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem).LongPathsEnabled
([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
```

Expected, in order: a `git-lfs/<version>` line, `1`, and `True` (an elevated shell, which has the symlink right;
Developer Mode is the header's other way to it). The administrator's SSH session on the 2026-11-06 PC printed all three.

On the host, `<root>` holds the engines, the jobs and their logs, and `<models>` the model files. The executor's defaults
are `%USERPROFILE%\bench` and `%USERPROFILE%\models`; `BENCH_WINDOWS_ROOT` and `BENCH_WINDOWS_MODEL_DIR` name others.
The LiteRT-LM rows run the build in `<root>\engines\litert`. `<host>` is the SSH host (`BENCH_WINDOWS_SSH_HOST`,
default `winpc`) and `<yours>` a name of yours for your build. The `powershell` blocks run on the host
(`ssh <host> '<line>'` runs one from the Mac), the `bash` ones on the Mac from the repo root.

1. Fetch the DirectX shader compiler on the host. With neither `dxcompiler.dll` nor `dxil.dll` beside the tool, Dawn's
   Direct3D 12 backend does not create a device, and the tag's prebuilt DLLs have neither; the rows run with both. The PyPI
   wheel `litert-lm-api` of the tag's version carries them (0.19.0 for v0.19.0; their sha256s are in
   `windows/engine-pins.json`):

   ```powershell
   & "C:\Program Files\Python313\python.exe" -m pip download litert-lm-api==0.19.0 --no-deps -d C:\src\wheel
   tar.exe -xf C:\src\wheel\litert_lm_api-0.19.0-py3-none-win_amd64.whl -C C:\src\wheel
   ```

   The two DLLs are then in `C:\src\wheel\litert_lm`, the build's `-DxcDir`.

2. Build the engine on the host. LiteRT-LM has no Windows release asset, so the build is the host's own: a full compile
   took 49 min on a 16-core laptop (2026-11-05, the external repositories already fetched by an attempt that had
   failed), 14 min for a later one in a new output base on the same PC (2026-11-06). The script clones LiteRT-LM into
   `-Src` when it is not there. Copy the script over from the Mac and start it through WMI, so that the build outlives
   the SSH session:

   ```bash
   scp windows/build_litert_lm.ps1 <host>:C:/src/build_litert_lm.ps1
   ssh <host> 'Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = "powershell -NoProfile -ExecutionPolicy Bypass -File C:\src\build_litert_lm.ps1 -Tag v0.19.0 -Label v0.19.0-<yours> -Src C:\src\LiteRT-LM -OutputBase C:\bzl -EngineDir <root>\engines\litert -DxcDir C:\src\wheel\litert_lm -Log C:\src\build.log" }'
   ssh <host> 'Get-Content C:\src\build.log -Tail 3'
   ```

   `ReturnValue` 0 means PowerShell started; the log's first line follows within seconds, and no log after a minute
   means the script's path in the command line is not there (PowerShell started and exited at once; a wrong `-Src`,
   `-OutputBase` or `-EngineDir` still writes a log). Step 4 can run while it builds. The log ends with
   `staged <EngineDir>, exe sha256 <sha>` or with `ERROR: <why>`, and the script stops its Bazel server after the build.
   When the build dies with `Server terminated abruptly`, read Microsoft Defender below. Give each build a label of its
   own: two builds of the same commit and flags came out the same size and 9 bytes apart (one GPU run of the second
   matched the row), so their sha256s differ. A record names the label in `conditions.engineBuild` and the build's
   version in `engineVersion`, and the executor starts no job when the sha256s of the tool and DLLs on the host do not
   match the label's entry (Run). `windows/engine-pins.json` lists one LiteRT-LM build, `v0.19.0`, the one the
   dashboard's rows ran. For your own, copy the entry the script wrote beside the tool to the Mac (`<root>` with forward
   slashes here) and point `BENCH_EXTRA_PINS` at it:

   ```bash
   scp <host>:<root>/engines/litert/pins.json pins-v0.19.0-<yours>.json
   ```

3. For the NPU row (the CPU and GPU rows skip this step), copy the OpenVINO runtime that build fetched to
   `<root>\engines\openvino`: `<OutputBase>\external\intel_openvino\openvino\runtime\bin\intel64\Release\*` and the
   non-debug DLLs of `...\runtime\3rdparty\tbb\bin`. The dispatch finds it on `PATH`, which the executor sets for that
   row only. `openvino_dir` of the release's `windows/engine-pins.json` entry names the folder: the weekly lists leave out
   the NPU row of a release whose entry names none, since another release's runtime is not the one its dispatch was built for.

4. Put the model files in `<models>` on the host and check each against the sha256 the Hub lists for it (`lfs.oid` in
   the listing below); this step needs nothing from steps 1 to 3 and can run while the build does. The repos are not
   gated, so no token is needed:

   ```powershell
   curl.exe -sSL --fail --create-dirs -o <models>\gemma-4-E2B-it.litertlm https://huggingface.co/litert-community/gemma-4-E2B-it-litert-lm/resolve/main/gemma-4-E2B-it.litertlm
   (Get-FileHash -Algorithm SHA256 <models>\gemma-4-E2B-it.litertlm).Hash.ToLower()
   ```

   The example below reads one Hub repository. For the files each list needs, look up the
   `file=` values in `windows/model-files.json`. The first two parts of `repo` name the Hub repository.
   Any later part names a folder inside that revision, as for the Qwen3 pure Q4_0 files.

   ```bash
   curl -s https://huggingface.co/api/models/litert-community/gemma-4-E2B-it-litert-lm/tree/main | python3 -c 'import json, sys; [print(f["lfs"]["oid"], f["size"], f["path"]) for f in json.load(sys.stdin) if "lfs" in f]'
   ```

## Run

```bash
BENCH_WINDOWS_SSH_HOST=<host> BENCH_WINDOWS_ROOT='<root>' BENCH_WINDOWS_MODEL_DIR='<models>' \
BENCH_WINDOWS_DEVICE_MODEL='<model> (<CPU> / <GPU>)' BENCH_WINDOWS_VK_DEVICES=0 \
BENCH_EXTRA_PINS=pins-v0.19.0-<yours>.json \
python3 scripts/windows_ssh_executor.py matrices/dashboard-windows-v1.cells --campaign <date>-windows \
    --litert-label v0.19.0-<yours> \
    --model-file litert-lm:litert-community/Qwen3-0.6B=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm:343490560 \
    --model-file llama.cpp:ggml-org/Qwen3-0.6B-GGUF=Qwen3-0.6B-Q4_0.gguf:428970080 \
    --model-file litert-lm:litert-community/Qwen3-1.7B=Qwen3_1.7B.litertlm:1754890240 \
    --model-file litert-lm:litert-community/Qwen3-1.7B=Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm:977184032 \
    --model-file llama.cpp:mlboydaisuke/edge-llm-bench-files/Qwen3-1.7B=Qwen3-1.7B-Q4_0-pure.gguf:1149231488 \
    --model-file litert-lm:litert-community/gemma-4-E2B-it-litert-lm=gemma-4-E2B-it.litertlm:2481831936 \
    --model-file litert-lm:litert-community/gemma-4-E2B-it-litert-lm=gemma-4-E2B-it_intel_PTL.litertlm:2948333568 \
    --model-file llama.cpp:unsloth/gemma-4-E2B-it-qat-GGUF=gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf:2620370976 \
    --model-file litert-lm:litert-community/Qwen3-4B=qwen3_4b_mixed_int4.litertlm:2272935936 \
    --model-file llama.cpp:mlboydaisuke/edge-llm-bench-files/Qwen3-4B=Qwen3-4B-Q4_0-pure.gguf:2269269408 \
    --model-file litert-lm:litert-community/gemma-4-E4B-it-litert-lm=gemma-4-E4B-it.litertlm:3486040064 \
    --model-file llama.cpp:unsloth/gemma-4-E4B-it-qat-GGUF=gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf:4215695776
python3 scripts/build_summary.py
python3 scripts/render_dashboard.py --cells matrices/dashboard-windows-v1.cells
```

This standalone command needs the package described below and every file its `--model-file` lines name in `<models>`. A job
whose model file is missing stops before its first run. For one cell, the skill has the block
(`skills/run-edge-llm-bench/SKILL.md`, "A Windows PC over SSH"), with how to read the records. They land in
`results/raw/<campaign>/`: one `.jsonl` per row with a line per record, the generated texts in `decoded/`, the host's
logs in `host-logs/<invocation>/`. The host's account name does not reach that folder: the executor writes `C:\Users\USER`
for the account's own folder in every path of the logs it copies, and the records are made from those logs.
`python3 scripts/hide_windows_account.py results/raw/<campaign>` does the same in place for files that came another way, and
`--check` exits 1 when a name is still there.

The llama.cpp rows need no step on the host. The executor downloads the zips `windows/engine-pins.json` pins into
`windows/bin` on the Mac (`BENCH_WINDOWS_BIN_DIR` names another dir), checks each zip's size and sha256, and expands them
on the host into `<root>\engines\llama-cpu`, `<root>\engines\llama-gpu` (the Vulkan asset) and `<root>\engines\llama-cuda`
(the CUDA asset, with the CUDA runtime zip of the same release expanded into the same dir). It skips a dir whose
`llama-cli.exe`, `llama-server.exe` and every DLL the registry lists for the label already have the registry's sha256s, and stops with
`error: ...` when any of them still differs after the copy. A record names the label in `engineVersion` only when the
files in the run's dir matched it (`unknown (<files> unmatched in <label>)` otherwise).

`--litert-label` names the local build for LiteRT-LM rows without `engine=package`. Use your own label with `BENCH_EXTRA_PINS`, or `v0.19.0` on the host
whose build `windows/engine-pins.json` lists. Before the job is staged, the executor stops with `error: ...` and exit 1
when the label is in neither registry or when the files in `<root>\engines\litert` are not that label's build. It stops too
when `BENCH_EXTRA_PINS` holds a label `windows/engine-pins.json` has already. After the
job it exits 1 when a run is not clean (its record's `conditions.exitCode`, `textCheck` or `protocolFlags` says why),
when the job failed on the host, or when fewer runs came back than the cells file plans
(`== N of M planned runs did not run on the host`): on 2026-11-06 Windows Update restarted the PC one run into a
set of runs. The stopped job's `job.done` still read `OK`. Repeat an interrupted set of runs under a new `--campaign`, because the
same campaign appends to its records.
`BENCH_WINDOWS_DEVICE_MODEL` is the record's `device.modelIdentifier`, which the summary's `device` column carries as
written. It identifies the hardware, just as model codes do on other platforms (`SM-S942Q`, `Mac16,9`), and another spelling is
another device there. Build it from the host's own names
(`ssh <host> '(Get-CimInstance Win32_ComputerSystem).Model; (Get-CimInstance Win32_Processor).Name; (Get-CimInstance Win32_VideoController).Name'`),
by the rule the 2026-11-05 rows followed: `<Win32_ComputerSystem model> (<CPU> / <GPU>)`, the CPU's name without
`Intel(R) ` and `(TM)`, and the discrete GPU, which the GPU rows without `adapter=` run on (the NVIDIA one), without
`NVIDIA GeForce ` and its last word `GPU`; the Intel GPU's line is not used. An `adapter=igpu` row runs on the same PC and
carries the same string: its arm says which GPU. On the 2026-11-05 PC the rule gives
`Stealth 16 AI+ B3WI (Core Ultra 9 386H / RTX 5080 Laptop)`; a PC of the same model and parts gives the same string. The
rule is based on the PC used for these benchmarks, which has an Intel CPU and an NVIDIA GPU. For other hardware, choose one string of
the same form and keep it for every set of runs on that PC. Unset, it is the `Win32_ComputerSystem` model alone, which names
neither the CPU nor the GPU. The executor does not rebuild `results/summary/`; the `build_summary.py` line does.

A stopped job picks up again with `BENCH_WINDOWS_INVOCATION=<invocation>` and keeps the runs it has. Give it the cells
file, the `--model-file` words, the `--passes` and the `BENCH_WINDOWS_LITERT_DIR` it was started with: the job knows a
finished run by its row number alone. Before it starts again, and before any record is written, the model file, the engine
folder, the prompt file, the number of passes and llama.cpp's context size (`-c`) of every finished run (its JSON and its
start line in `job.log`) are compared with its row's; a difference stops the command with both names. A `llama-server` run
gets its text in a request, which its log does not name: before the job starts again, the request of its last start
(`<root>\jobs\<invocation>\requests`) is compared with the one its row sends today. Other rows, another file, context
size, pass count or build are a new invocation.

### 1,024 prompt tokens, 256 generated tokens

`matrices/dashboard-windows-native-v1.cells` runs `native-benchmark-1024x256`, each engine's own benchmark with the token
counts forced, by the phones' rules (`android/bench/run_cell.py` builds the command lines). The command is the one above with
this list and its model files. LiteRT-LM rows carry `regime=warm`: `--benchmark` runs five iterations in one process, five
passes. llama.cpp rows run `llama-bench.exe` of the pinned asset, twice for each run: the prefill launch, then the decode
launch on a 1,024-token context, five repetitions each. `llama-bench` runs the whole prompt once untimed before its first
prompt repetition, and one token before its first reply repetition, so prompt repetition n is pass n + 1 and reply
repetition n is pass n.

A run is one record, and its speeds are the middle one of passes 2 to 4, for the prompt, the reply and the first token each
(`bench_common.launch_rows`); the mean that `llama-bench` prints is not used. The row is the median of its runs. The record
keeps the passes in `conditions.launchPasses`: `pass`, the three speeds, the two token counts, `endReason`, `flags`.
LiteRT-LM's are 1 to 5, llama.cpp's 2 to 5, and `samples_ts` in `conditions.launches` has all ten repetitions. The fifth pass
is in no number; it shows whether a launch was still getting faster. A run with a flag keeps its passes and has no speed.
Allow `runs=4` for three counted launches when one prepares caches (`conditions.launchFirstEver`, `metrics.firstEver`).
llama.cpp on the CPU builds none.

Work that other programs do beside a launch takes it out of no number. Where a job made a launch again because of it, the earlier
one lies in `host-logs/<invocation>/disturbed/`, the last one's JSON names it with the reason (`repeated`), and both have a
record; the earlier one's says the reason (`conditions.madeAgainFor`). That holds for a login to the PC too, and the number says
during how many of its launches there was one. A failed launch that the job repeated has no record.
For a local LiteRT-LM build the earliest successful launch marks the cache build.
llama.cpp's prompt and reply are separate launches. One may have run more often than the other. The k-th
of each by the clock are run k, and the last runs of a row have a prompt or a reply alone. A llama.cpp label
needs its `llama_bench_files` in `windows/engine-pins.json`.

An older record has no `conditions.launchPasses`. LiteRT-LM's holds the second of two iterations. llama.cpp's holds the mean of
five repetitions where its commands have no `-r`, and the summary reads the middle one of the same three from its log
(`methodology/fairness-rules.md` same-pass-rule). A record with too few repetitions keeps one, and its cell says
`(one repetition only)`.

`--native-passes 4` leaves out the fifth pass of both engines, which no number reads; for a list with slow rows.

### Google's package

A LiteRT-LM row with `engine=package` runs Google's own wheel for Windows, `litert-lm-api` on PyPI, instead of the program that
`windows/build_litert_lm.ps1` builds. `windows/litertlm_package_windows.py` runs all passes in one process.

Each benchmark pass in `conditions.launchPasses` has its own `firstStepAtMostMS` when the log gives a bound.
It includes any gaps left after subtracting loading, earlier passes and the current prompt from the time to the first token.
For chat, `metrics.firstTokenLatencyMS` and `metrics.firstTextLatencyMS` start at the call with the prompt.
Older logs that timed only the first text put that time in `firstTokenLatencyMS` and name the clock in `conditions.firstTokenClock`.

`conditions.engineSettings.cache_dir` says `directory` on the CPU and `:nocache` on the GPU.
On the CPU, only launches that log a load of an unchanged weight cache count. Any launch that writes it is out,
including a repeat. The log and the files before and after each launch give `conditions.engineCache.xnnpackWeightCache`
(`built`, `loaded` or `absent`). The GPU package leaves caching off. A comparison keeps its own files across runs.
A standalone job shares a private folder per model and wheel across tasks and leaves 5 GB free.
The weekly job separates the two tasks even on a retry. Each CPU package row takes four launches.
The cache writer stays in the host logs alone. The three remaining launches need evidence of a load.
Before the first run, the job grants each private folder one model file's size in order of first use.
It keeps the disk minimum free (45 GiB for the weekly job by default). A folder that does not fit costs only
its CPU rows. A smaller folder later in the list can still fit. The weekly job records each reason in
`SESSION.json` and retries those rows at the next slot. If every row lacks room, the list fails.
A resumed job reuses marked folders. It can start a missing folder only if none of its rows has run,
so a later launch cannot silently rebuild weights that an earlier launch used. The job drops its weights on exit.

The weekly job reads model subfolders and revisions from `windows/model-files.json`. It checks the
local files by SHA-256 and downloads missing content. A row with `drafter-file=` needs an entry for that
file too; without it, both halves of the pair are left out. For a missing package it downloads the pinned
wheel, unpacks it, checks the library and links `py` to the host Python. The default installation is
`C:\Program Files\Python313`. Set `BENCH_WINDOWS_PYTHON_HOME` on the sending host for another location.
A release comparison requires a separate wheel entry, including its library hash and the CPU library
observed for each file. A registered local build alone only supplies the rows that run that build.

`litert-lm-package` in `windows/engine-pins.json` names the wheel, its sha256 and the sha256 of `litert-lm.dll` in it, and the folder under
`<root>\engines` where all of it lies: the wheel, its contents unpacked in `package\`, the worker, `engine_settings.py` and `litertlm_timing.py` beside them, `py\` (a link to
Python 3.11 or later) and `pyreal\` (a copy of `python.exe`). Nothing is installed. A row with `adapter=igpu` starts the copy, because
Windows keeps its GPU preference under the whole path of a program; `BENCH_WINDOWS_PYTHON_HOME` names the Python it belongs to.

On the CPU the engine chooses between YNNPACK and XNNPACK by what is in the model file. `ynnpack_by_file` holds what one run of each file
showed. To add a file, run it once and read `Replacing ... with delegate (YNNPackDelegate)` in its log. A launch does not count when its log
shows the other state, when the wheel or the library is not the pinned one, when a thread count was passed, when a pass is missing, or
when a GPU row ran on another GPU or names none.

### Several passes of a text task

Every text row makes two or more passes of the same task in one engine process (`--passes`). From four passes on, the number
of a launch is the middle one of its passes 2 to 4. With fewer it is the first pass. LiteRT-LM's tool makes the passes itself (`--num_iterations=2`). llama.cpp's
`llama-cli` cannot: its next turn reads the text from the prompt cache. So a llama.cpp text row runs `llama-server.exe` of the
same release with `llama-cli`'s own flags, and the job sends it the request `llama-cli` would send, twice, with Windows'
`curl.exe`. The flags that are new (`parsers.LLAMA_SERVER_FLAGS`): one slot, as `llama-cli` has; no reuse of a prompt; and
no checkpoints of the cache, which llama.cpp writes inside the prompt's clock for a later turn on Gemma 4. The numbers are
the server's own `timings`. The sampler is `llama-cli`'s, temperature 0 and nothing else from us (`conditions.sampler`).

A record holds one pass, with the phones' fields: `conditions.iterationIndex` (1, 2, ...), `regime` (cold or warm),
`countedPass` (the launch's last pass; which passes the number reads: below) and `launchFirstEver` (this launch built the engine's or the driver's caches, so none of its
passes counts).
`conditions.serverEnd` says how a llama.cpp launch ended, and `exitCode` is null there because the job ends the server. The
record of the first pass also holds `metrics.startToFirstTextFromLogMS`: from the start of the program to the first word, by the
wall clock, loading inside. llama.cpp's is the first visible text: the end of the answer at the client less the engine's own
time from that text on (the job looks every 50 ms whether the server is ready, so up to 50 ms and the start of `curl.exe`
are in it); LiteRT-LM's, from v0.21.0, is the engine's first token, in
steps of 10 ms.

`--passes N` makes N passes in every text launch, of either runtime, and keeps them all in the records. The middle one of
passes 2 to 4 is taken for the prompt speed, the reply speed and the first token each. A fifth pass is in no number: it shows
whether the launch was still getting faster (`methodology/fairness-rules.md` cold-warm-split).

A label needs its `llama_server_files` in `windows/engine-pins.json`. A llama.cpp record
of a text task without `conditions.countedPass` holds `llama-cli`'s one pass.

`--in-turn` makes the runs of one model on one place of compute take turns between the runtimes: run 1 of each, run 2 of
each, and so on. The Intel GPU and the NPU keep to themselves, because the job removes a model's GPU caches whenever the
adapter changes.

`--dry-run` prints the job and each launch's command line as the host runs it, and asks the host for nothing.
`python3 scripts/run_windows_matrix_selftest.py` checks the plan, the command lines and the records without a PC.

Four settings bound the time a list takes. `BENCH_WINDOWS_BETWEEN_RUNS_SECONDS` is the pause after each launch (default 30).
`BENCH_WINDOWS_QUIET_WAIT_MINUTES` is how long a launch waits for a quiet host (default 30).
`BENCH_WINDOWS_RUN_TIMEOUT_SECONDS` ends a launch that hangs (default 1800). With
`BENCH_WINDOWS_STOP_AT=<YYYY-MM-DDTHH:MM, this machine's clock>` the job starts no launch at or after that time; the
records of what ran are written, and the executor exits 1 because the list is not complete. A file `job.stop` in the job's log folder on the host ends it the same way
before its next launch (`windows_ssh_executor.stop_job`).

While the job runs, the executor waits for it through one SSH session: a PowerShell loop on the host reads `job.log` and
`job.done` in the job's log dir every 5 s (two file reads, no WMI), sends `job.log`'s new lines, which the executor
prints as `host: ...`, sends a keep-alive line (`ALIVE`) after 60 s without one, and ends when `job.done` appears. The
executor closes a session that sends nothing for 180 s; a session that ends before `job.done` is opened again 30 s later
and goes on from the next line of `job.log`. When none of the loop's lines has come for 600 s, the executor stops with
`error: host unreachable for 600 s` and exit 1, and the job goes on on the host for `BENCH_WINDOWS_INVOCATION` to pick
up. The executor's own SSH connections are those that stage the job, the wait's session (one, unless it drops) and the
copy of the logs.

On a host shared with other work, `BENCH_WINDOWS_BUSY_FILE` (a path on the host) and `BENCH_WINDOWS_BUSY_LABEL` (default
`windows-job`) name a marker file. At its start and before each run, the job waits while the file holds another label
(one read a minute), takes it over once it is 120 min old, and writes `<label> <time>` into it; at its end it removes the
file if the text still starts with `<label> `. A marker that already starts with `<label> ` counts as the job's own. The
executor copies the logs back after the job has removed it; the copy reads files and measures nothing. To hold the
marker past the job, wait until the file is absent, write `<label> <time>` into it yourself with a label of yours (not
`windows-job`, which a job run with the default label takes for its own), rewrite it within every 120 min (a job takes
an older one over), leave the two variables unset, and remove it at the end.

**The weekly lists run without the machine that sent them.** `windows/run_week.ps1` runs on the host, decides whether it is
free and quiet, sets and removes the marker file above, and runs each list with `run_job.ps1 -Undisturbed`;
`scripts/windows_week.py` sends the folder and fetches it at the end (docs/dashboard-recurring-job-v1.md, section 22).
With `-Undisturbed` a run is made again when an SSH connection reached the host inside it, adb.exe or the network was busy
during it (`conditions.otherWork`: a file on its way to a phone needs no connection to this host), free memory fell below
4 GiB (`conditions.freeMemoryGiB`, read twice a second), the other programs together used at least 4 cores on average
(`conditions.othersInside`, from each process's own processor time, by class: Windows' own, the
bench's tools, others; the names stay on the host in `others-at-work.log`), or Windows' search indexer was at work right before or after it.
A run after the first of its row that had to build its model's GPU caches is also in no number (a run of the same model on the
other GPU takes them away): it is made again, with the caches there. When that does not come about it stays, in no number, and the
row keeps its other runs.
None starts with less than 12 GiB free. A run is made again `-Repeats` times at most (default 2). The ones moved aside are in
the log dir's `disturbed\`, and the last run's record names them (`conditions.repeated`). Successful earlier attempts have
their own records with `conditions.madeAgainFor`. A run waits for others' work as below.
Windows' own work (the indexer, and for an NPU or Intel GPU row whatever uses the GPU and NPU engines) puts it
off to the end of the list, where all such runs together wait `-WindowsWaitMinutes` (default 45). What still did not run
is in `left-out.json` with the reason, and the job ends `OK`.

A list of the 1,024 / 256 task alone runs with `-RepeatBesideOthers` as well: a run is also made again when other programs used
half a core or more (a whole core for a GPU or NPU row) in the second before or after it, or 0.6 of a core on average inside it
(two for a GPU or NPU row, where the driver's own work counts too), `-Repeats` times at most and only while the rest of the list still ends by `-StopAt`. When it is not made again, the run stays and counts, and its record says so:
`conditions.othersBeside` has the cores before and after, both lines, and `notAgain` with the reason.

In every weekly list a run on the processor starts 90 seconds at the earliest after a run of 15 seconds or more on a GPU
(`-AfterLongGpuSeconds`): right behind one the processor keeps a lower clock for the better part of a minute. How many runs on
the processor had a clock under 92 % of the highest one of their row all the same stands in the list's ledger line.

A weekly record says what it measured: `model.sha256` is read from the file's bytes on the host before the lists start (a
file with another sha256 is fetched again, or its rows are left out), and `metrics.harnessStamp` starts with
`2026-12-windows-undisturbed-v1`, where the records of the lists started by hand say `2026-10-windows-cli-v1`.

Before each run the job waits, at most 30 min (`-QuietWaitMinutes`), until the host is quiet: in each of three
one-second windows in a row, the CPU time all processes used (each process's `TotalProcessorTime` read at the window's
start and end, the Idle process left out, a process that started inside the window counted from zero) stays under 25 %
of all logical processors (`-QuietCpuPercent`), and the NVIDIA memory in use under 800 MiB (`-QuietGpuMiB`); an
`adapter=` run also waits until the GPU engines' use sums under 10 % (`-QuietGpuEnginePercent`, the **Two GPUs**
bullet below). The record says how the wait ended (`conditions.hostBefore.quietGate`: `quiet`, or `timeout` when the run
started past the wait) and carries a one-second reading of the same kind right before the engine starts and another
right after it exits (`hostBefore.cpuBusyPercent`, `hostAfter.cpuBusyPercent`). One read of Windows' `Processor`
counter set (`Win32_PerfFormattedData_PerfOS_Processor`, not the `Processor Information` set `conditions.hostCpu`
reads), `_Total` instance, taken before each run, sits beside it and judges nothing (`hostBefore.processorTimePercent`,
`% Processor Time`; `hostBefore.idleTimePercent`, `% Idle Time`). Records without `hostBefore.processorTimePercent` come
from the earlier job, whose gate and `cpuBusyPercent` read that `% Processor Time` instead. On this PC, with the laptop
maker's performance mode (MSI Center, Extreme Performance; no record or host log carries the mode), that counter can
read far above the processes' own CPU time: on 2026-11-09 at 22:38 three reads gave 26, 20 and 13 %, with `% Idle Time`
at 88, 88 and 94 %, while a read of the processes' CPU time over the same seconds gave 1.77 s in 5.8 s (about 2 % of the
16 logical processors).

Each record also carries two reads the job took on the host around its engine process: the SSH connections that
reached the host meanwhile (`conditions.sshConnections`) and the logical processors' counters over it
(`conditions.hostCpu`); neither takes a run out of a number, and the pages say during how many launches there was a login. `conditions.sshConnections` holds the SSH connections the
host's sshd accepted from the run's start to its end: their number (`accepted`) and each one's second into the run
(`atSeconds`), read after the run from the host's `OpenSSH/Operational` event log, where OpenSSH writes one `Accepted`
event per connection; a session opened before the run and still open during it is not counted. The executor's wait
is such a session, opened before the job's first run, so a run with no other SSH client counts none; a wait session
opened again after a drop counts in the run it falls in. The log is circular (1 MiB: about
7 h of this PC's SSH traffic on 2026-11-07) and is read right after each run; a run whose start the log no longer
reaches by then (it turned over or was cleared during the run), or a run on a host whose log cannot be read, gets
`accepted: null` and the reason.

`conditions.hostCpu` holds, for each logical processor and for `_Total`, the share of time it was busy with any process
(`busyPercent`, the `Processor Information` counter `% Processor Time`) and its performance against what Windows calls
the processor's nominal performance (`performancePercent`, `% Processor Performance`, which can read over 100), both
averaged over the run from reads right before the engine starts and right after it exits (`seconds` apart). It also
holds the lowest `% Performance Limit` (`performanceLimitPercent`) of the reads after the first (one every 5 s while
the engine runs, and the one after it exits) and the `Performance Limit Flags` any of the reads held
(`performanceLimitFlags`, OR-ed, only where not 0); `limitReads` says how many reads were taken and is left out when
fewer than two were, in which case both come from the read after the engine exits. Every iteration record of a run
carries the run's values. `host.json` lists each logical processor's efficiency class, core, last-level cache index
(`llc`: processors with the same index share that cache) and `maxMhz` (`cpuSets`), by which to read the keys of
`hostCpu`. Records from the sets of runs up to `2026-11-07-windows-igpu` carry neither key: the job read neither then.

Before its first run the job reads the sha256 of every model file of its list and keeps it beside the file
(`<file>.sha256.json`, with the size and the time of writing it was read at), so that a file is read again only when one of
the two changes. Each run's JSON holds the hash of the file it loads (`modelSha256`), and its records carry it
(`model.sha256`), with which run of its process each is (`conditions.run`, `runs`; a llama-bench record is two processes and
says in `llamaBenchTests` which repetition each number is) and `provenance.runnerForm` 2. `scripts/session_check.py`
refuses a record of that form that lacks one of these, the CPU threads or the context size (`conditions-missing`). The job
that reads a new file holds it in Windows' file cache afterwards, so the first load of that job may be from memory.

Right after the job finds a run's engine process, it sets that process to High QoS (`SetProcessInformation`,
`ProcessPowerThrottling`: `ControlMask` `PROCESS_POWER_THROTTLING_EXECUTION_SPEED`, `StateMask` 0) and reads the value
back (the state before the set is not read); the value belongs to that process and ends with it. Without it, Windows'
own heuristics pick the level of the engine, a process with no window that the job starts through `cmd.exe`, the job
itself started by the executor through WMI. `BENCH_WINDOWS_ENGINE_QOS` (the job's `-EngineQos`) is `on` by default;
`off` sets nothing, as the job did before `-EngineQos`, and `alt` sets it on every other run of a row (runs 1, 3, ... of
rows `r00`, `r02`, ... and runs 2, 4, ... of the other rows, the `rNN` of the host logs, so that each row holds both
states). Each record carries what the job did (`conditions.engineQos`): `mode`; `state` (`high`; `none` when the mode
set nothing for that run; `no-pid` when the job found no engine process, so nothing was set; `error` when a step
failed); the `error` key (the failed call and Windows' error code, `Add-Type:` and the compiler's message when
`Add-Type` could not compile the call's code, or an exception's message); `engineStartToSetSeconds`, from the engine
process's start to the set; and the masks read back (`readBack`; a `high` whose read back failed carries `error` in its
place). Nothing in the harness judges it. Records from the sets of runs that ran the job before `-EngineQos` lack the key.

Each run's host log (`host-logs/<invocation>/r<NN>_run<N>.json`) also holds the NVIDIA GPU's state, one `nvidia-smi`
read each (name, driver, P-state, temperature, graphics and memory clocks, power, utilization, memory used), taken
before the engine starts (`before.gpu`, which the record carries as `conditions.hostBefore.gpu`) and after it exits
(`gpuAfter`, read after the run's CPU, top-process and SSH-log reads, a second or more later), on every row. On a GPU
row (an `adapter=igpu` one too) the job waits 2 s after `before.gpu` before it starts the engine (the job's
`-AfterGpuReadSeconds`, default 2, which the executor does not set); each run's host log holds the seconds measured from
that read's end to the run's start, when the job launches the engine (`gpuReadToStartSeconds`; on a CPU row, the same
span with no wait). The sets of runs before `2026-11-07-windows-gpuwait-on-a1` and the `2026-11-07-windows-gpuwait-off-*`
ones ran the job without the wait; their host logs lack the key (Reproducibility). While
the engine runs the job takes none, unless `BENCH_WINDOWS_GPU_SAMPLE_SECONDS=N` asks for one every N s on a GPU row (an
`adapter=igpu` one too): `gpuSamples`, with each read's start and end in seconds from the run's start in
`gpuSampleWindows`. Each run's host log names the N it ran with (`gpuSampleSeconds`) and when the engine's process
started (`engineStartSeconds`). The job's loop, which reads the engine's peak memory about every 500 ms and the CPU
counters every 5 s, stops while each read runs (36 to 77 ms in most reads of the `2026-11-07-windows-gpuread-on-*`
sets of runs, up to 0.86 s). The harness checks none of these values, and graphics clocks no GPU runs at appear among them
(up to 41767 MHz in the committed 2026-11-05 host logs). The sets of runs up to `2026-11-07-windows-wait-session-2` ran a
job that took one every 5 s while a GPU row's engine ran (none for a run of about 5 s), and their host logs have neither
`gpuSampleWindows` nor `engineStartSeconds`.

## What a Windows machine does differently

- **System code page.** MSVC reads BOM-less UTF-8 sources in the system code page. On a Japanese Windows (932) the
  build stops in litert's `stablehlo_reduce_window.cc` with `C4430`, and a string literal elsewhere could change with no
  error, so the build script passes `/utf-8` to every action.
- **Microsoft Defender and Bazel's Java.** On 2026-11-06 Defender stopped the Bazel server 90 s into a build on a new
  output base, while Bazel unpacked the external repositories. It reported `Behavior:Win32/RansomJav.AB!MTB` on the JDK
  that Bazel bundles (`%USERPROFILE%\_bazel_%USERNAME%\install\<hash>\embedded_tools\jdk\bin\java.exe`), stopped the
  process, left the file in place and quarantined nothing. The same Bazel had built on this PC the day before. Bazel
  prints only `Server terminated abruptly (error code: 2, error message: 'Stream removed')`; the event log
  `Microsoft-Windows-Windows Defender/Operational` has the reason (events 1116 and 1117). The build went through after
  adding both `Add-MpPreference -ExclusionProcess <that java.exe>` and
  `Add-MpPreference -ExclusionPath <output base>,<source dir>`, with no detection in the three builds that followed.
  `Remove-MpPreference` with the same values undoes them. A new Bazel version installs under a new `<hash>` dir, so the
  process exclusion has to be added again. The exclusions are the fix for that stop, not a setup step: a build that is
  not stopped needs neither.
- **DirectX shader compiler.** With neither `dxcompiler.dll` nor `dxil.dll` beside the tool, Dawn's D3D12 backend does not
  create a device (`DynamicLib.Open: dxcompiler.dll Windows Error: 87`). The tag's `prebuilt/windows_x86_64` has neither,
  and the README note its build doc links to is not there; the PyPI wheel `litert-lm-api` carries both (`-DxcDir`).
- **Two GPUs.** A LiteRT-LM GPU row takes the discrete one, and the record keeps and checks LiteRT-LM's
  `Selected adapter:` line, because the flag is not what picks it. `--preferred_device_substr=Intel` still selected the
  NVIDIA GPU: the value reaches the delegate's options, nothing on the WebGPU path reads it at this tag's litert pin, and
  ml_drift's `webgpu/environment.cc` asks Dawn by a power preference that comes from the GPU priority. Windows' per-app
  graphics preference does move it: `GpuPreference=1;` under `HKCU:\Software\Microsoft\DirectX\UserGpuPreferences`, with
  the tool's path as the value's name, selected `Intel(R) Graphics`. The `adapter=igpu` rows (arm `litert-lm-gpu-igpu`)
  use that. `run_job.ps1` sets the value right before each of their runs and removes it right after, in a `finally`,
  and writes both to `job.log`. It stops the job when the value cannot be removed: a value left on the exe would move
  every later run of it, the discrete GPU's rows included. Every LiteRT-LM run first removes a value it finds on the
  tool (a job stopped mid-run leaves one). The engine's GPU caches beside a model
  (`<file>_<n>_<n>_mldrift_program_cache.bin` and `..._mldrift_weight_cache.bin`) carry no adapter in their names. The
  job removes them before a run on a different adapter from the one that wrote them; that run compiles and writes them
  again and is recorded as the cache build (`firstEver`). At the job's end it removes the caches the integrated GPU's
  runs wrote. Each GPU record keeps the adapter its log selected (`conditions.gpuAdapter`) and the preference value it
  ran under (`conditions.gpuPreference`). A run whose log names the other GPU, or an `adapter=igpu` run without its
  value, is flagged `backend-not-registered` and not counted. Before each `adapter=igpu` run the job's quiet gate also
  waits until the use of every GPU engine on the host sums under 10 % (`-QuietGpuEnginePercent`): the NVIDIA memory
  reading does not see the integrated GPU. The Vulkan llama.cpp takes `GGML_VK_VISIBLE_DEVICES`. The CUDA llama.cpp
  needs no variable: the NVIDIA GPU is the host's only CUDA device
  (`ggml_cuda_init: found 1 CUDA devices`, then `using device CUDA0 (NVIDIA GeForce RTX 5080 Laptop GPU)`), and the
  asset carries no other GPU backend.
- **The CUDA asset.** b11721 publishes two Windows x64 CUDA assets, built with CUDA 12.4 and with CUDA 13.4, and a CUDA
  runtime zip for each (`cudart-llama-bin-win-cuda-<version>-x64.zip`, with the `cudart64`, `cublas64` and `cublasLt64`
  DLLs). The `llama.cpp-cuda` row runs 13.4 with its runtime zip, both pinned in `windows/engine-pins.json`. The host has
  no CUDA toolkit; the NVIDIA driver (591.74 here) and the runtime zip are what the row needs. 13.4's `ggml-cuda.dll`
  carries kernels compiled for the RTX 5080's compute capability 12.0 (its log reads
  `CUDA : ARCHS = 750,800,860,890,900,1200,1210`). 12.4's carries compiled kernels for 8.6 and 8.9 only and PTX for 5.0
  to 9.0 (`ARCHS = 500,610,700,750,800,860,890,900`); that PTX the driver compiles for the GPU the first time a process
  loads it, and keeps the result in its own cache (`%APPDATA%\NVIDIA\ComputeCache`, which the job does not remove). In
  two runs by hand on this PC (not records), 12.4's first run took 200 s, its warm-up 1 min 48 s and its 20-token prompt
  87 s, with new files landing in that cache meanwhile; its second run took 4 s in all.
- **CPU threads.** The rows pass no thread flag, as on the Mac (Android's llama.cpp rows pass `-t 4` to fit their core
  mask), so each engine runs its default: LiteRT-LM's is 4, which the CPU row's record states (`conditions.threads`; the GPU
  and NPU rows' logs print no count, so theirs read `engine default`); llama-cli's was 16 on this 16-core CPU, where
  the Vulkan row's log prints it. On this hybrid CPU (4 P cores, 12 others), with the job's High QoS on, none of the
  other LiteRT-LM thread counts tried (1, 2, 3 and 6) was as much as 3 % faster for decode than its default of 4, and
  prefill was highest at 6, the largest count tried ([NOTES-v0.19.0.md](NOTES-v0.19.0.md), item 4, which also lists the
  counts above 6 and a process affinity on the P cores, measured only before the job set High QoS). Measure a count
  before passing one: `cpu-threads=<N>` on a LiteRT-LM CPU row passes `--num_cpu_threads=<N>`, and its records are an arm
  of their own (`litert-lm-cpu-threads<N>`).
  CPU rows with explicit counts use `threads=<N>` on a local build of
  LiteRT-LM (`--num_cpu_threads`), `threads=<reply> threads-prompt=<prompt>` on llama.cpp (`-t` of each `llama-bench` launch).
  4 and 16 are what the engines take by themselves. The rows stay the engine's own cells; the record holds the count the engine's
  log states (`conditions.threads`, for llama.cpp the reply's, and `threadsPrompt`), what the row asked for
  (`conditions.threadsAsked`) and both in the end of `harnessStamp` (`+threads-4`, `+threads-16-16`: prompt, reply). For one weekly
  run `logs/dashboard-job/<device>-cpu-threads.json` on the bench's host can say other counts, 1 to 16:
  `{"schema":"windows-cpu-threads.v1","litert-lm":8,"llama.cpp":{"prompt":16,"reply":8}}`. An engine that is not in it keeps its
  rows' counts. The file applies only to rows with `threads=`. A file that was used
  moves into the folder of its run.
- **YNNPACK.** `--enable_ynnpack=true` is refused by the tag's Windows build (`the YNNPACK accelerator is not registered
  or linked`), and `--define=litert_enable_ynnpack=true` does not build with MSVC: its dependency slinky stops at
  `slinky/base/arithmetic.h` with `C2665` on `__builtin_add_overflow`. Google's own package for Windows has the library
  (looked at: PyPI's litert-lm-api 0.21.0). In a trial it replied faster than our own build, with Qwen3 0.6B also when the library
  was switched off. So a CPU row of a program built by `windows/build_litert_lm.ps1` has no order on the pages, whichever release it
  is. The pages know Google's package by the checksums under `litert-lm-package` in `engine-pins.json`.
- **NPU without a bundle.** `--backend=npu` on the file without compiled graphs does not reach the NPU: the tool logs
  `No compiler plugin found` and creates an XNNPACK delegate for CPU. The row's `file=` has to be the SoC's bundle.
- **`gemma-4-E2B-it-gpu.litertlm`.** Its decoder section is `tf_lite_artisan_text_decoder`, which selects the engine
  `GPU_ARTISAN`. The tag's open source has no such executor, so a build from source stops at
  `NOT_FOUND: No available engine for backend: GPU_ARTISAN`. The GPU row measures `gemma-4-E2B-it.litertlm`.
- **The GPU accelerator is the one built from source.** It runs, and it is the form Google's PyPI wheel carries (its log
  says `Statically linked GPU accelerator registered`). `prebuilt/windows_x86_64/libLiteRtWebGpuAccelerator.dll` of the
  tag did not run with a tool built from the tag's source in any of the three combinations tried. With the LiteRT runtime
  built from source (a default-link-mode build with the default branch of `runtime/executor:default_static_gpu_accelerator`
  emptied, which `build_litert_lm.ps1` has no switch for, or `--define=litert_runtime_link_mode=dynamic` with the
  `libLiteRt.dll` that build makes), the DLL registers, selects the adapter and stops with an access violation inside the
  DLL at offset `0x58b811` (`0xc0000005`: nine of nine runs on the NVIDIA GPU on 2026-11-05, three of three across both
  GPUs on 2026-11-07). With the tag's prebuilt `libLiteRt.dll` next to the dynamic-mode tool, the run gets past that point
  and stops before printing any text, with `0xc0000409` in `ucrtbase.dll` (one of one on the NVIDIA GPU, two of two on the
  Intel GPU). The dynamic-mode tool runs on both GPUs with the accelerator DLL built in the same build; the rows do not
  use it.
- **The NPU file is per SoC.** `backend=npu` rows name the bundle of their SoC with `file=` and take no
  `context-tokens=`: the bundle's KV cache is fixed at export.
- **The Qwen3 rows.** They load the files the Android rows of `matrices/dashboard-text-v1.cells` load, under the same
  catalog ids. None of the three repos (`litert-community/Qwen3-0.6B`, `-1.7B`, `-4B`) lists an Intel bundle (read
  2026-11-07), so the Qwen3 blocks have no `backend=npu` row. Three of their four LiteRT-LM files were replaced on the
  Hub under the same names on 2026-10-31 (`Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm`, `Qwen3_1.7B.litertlm`,
  `qwen3_4b_mixed_int4.litertlm`). The
  runner labels a file by its name, and the names did not change, so by name alone a record would carry the earlier
  content's label. A record of one of those files from that UTC date on takes the replacement's recipe label from
  `REPLACED_FILE_LABELS` in `scripts/bench_common.py` instead, the table the summary corrects the Android rows of the
  same files with; the summary applies it to the Windows rows too.
- **The Gemma 4 E4B rows.** They load the files the Android rows of `matrices/dashboard-text-v1.cells` load, under the
  same catalog ids: `gemma-4-E4B-it.litertlm` on both LiteRT-LM rows (as the E2B block does with its file) and
  `gemma-4-E4B-it-Q4_K_M.gguf` on the three llama.cpp rows, which run with thinking off like the E2B GGUF
  (`--chat-template-kwargs`). `litert-community/gemma-4-E4B-it-litert-lm` lists no Intel bundle (read 2026-11-07), so
  the block has no `backend=npu` row. Both files were replaced on the Hub under the same names before these rows were
  added: the `.litertlm` on 2026-05-04 (its card asks anyone who downloaded it before 2026-05-05 to download it again
  for speculative decoding), the GGUF on 2026-05-04 and 2026-07-17 (commits titled as chat template updates). The
  runs used the content the Hub served on 2026-11-07, each file's sha256 checked on the host against the Hub's
  before the first run. The `.litertlm`'s label (`wNa8o8`) is the one the 2026-07-17 audit set for Gemma 4 `.litertlm`
  bundles (`corrected_quant` in `scripts/bench_common.py`), after this file's replacement, and the GGUF's is the
  `Q4_K_M` of its name, so `REPLACED_FILE_LABELS` has no row for them.

## Reproducibility

The column was measured in seven sets of runs on the one PC: two back to back on 2026-11-05 (21:29 and 21:42 JST) and five
on 2026-11-06 (17:18, 18:39, 18:55, 21:32 and 21:46). Each ran `matrices/dashboard-windows-v1.cells` through the
invocation of the Run section, with the same engine files (the `host.json` for each set lists the sha256 of every `.exe`
and `.dll` in the engine folders under `<root>\engines`: 133 files, equal in all seven) and the same model files (sha256
equal to the Hub's), on AC power with Windows' balanced plan, with no LiteRT-LM cache present at its start (the job
removes any it finds; the 21:29 and 17:18 sets of runs found none), and every run clean (exit 0, text check passed, no
protocol flag) and quiet (`hostBefore.quietGate`: before the run, the host's CPU read under 25 % in three reads a second
apart and NVIDIA memory in use under 800 MiB). Each set of runs stands alone (`render_leaderboard.arm_row` per campaign).
The figures below are the change of a row's cold decode median between sets of runs, comparing the later set against
the earlier. `n` is the number of cold runs counted in the set: 2, and 3 on the llama.cpp CPU row (run 1 of the other rows is the
row's first process in the set of runs, `firstEver`, and is not counted). A row whose cold spread ((max - min) / median)
passes 5 % in a set of runs is not counted there (the spread rule) and reads `out`.

Windows Update restarted the PC for KB5127648 after the 17:18 set of runs: it initiated the restart at 17:29, before that
set's last run (with `TiWorker` in the run's `hostBefore.topProcesses`), the PC restarted three times between 17:31
and 17:35, and the update reported installed at 17:36: build 26200.6899 to 26200.9711, with the same GPU and NPU
drivers. `device.systemVersion` names that build from the 18:39 set of runs on.

The two pairs were measured at the same hour a day apart. The four differences compare each 2026-11-06 set of runs against
each 2026-11-05 set of runs.

| row | n | same night, 2026-11-05 | same night, 2026-11-06 | the 2026-11-06 pair against the 2026-11-05 pair, four differences | cold spread of the four sets of runs (21:29, 21:42, 21:32, 21:46) |
|---|---|---|---|---|---|
| `litert-lm-cpu` | 2 | -0.7 % | 0.0 % | -13.0 to -13.7 % | 0.91, 1.74, 1.28, 1.55 % |
| `litert-lm-gpu` | 2 | +1.8 % | out | out | 3.75, 2.08, 5.09, 5.89 % |
| `litert-lm-npu` | 2 | +0.2 % | +0.1 % | +1.7 to +2.0 % | 0.44, 1.03, 0.51, 0.21 % |
| `llama.cpp` | 3 | -0.6 % | -0.5 % | +5.1 to +6.2 % | 0.28, 1.69, 0.27, 3.21 % |
| `llama.cpp-gpu` | 2 | -0.3 % | +1.8 % | -18.6 to -20.3 % | 0.21, 0.37, 0.39, 3.61 % |

The other three 2026-11-06 sets of runs, each against 2026-11-05 21:42:

| row | 17:18, before the restart | 18:39 | 18:55 |
|---|---|---|---|
| `litert-lm-cpu` | +28.4 % | -14.1 % | -12.5 % |
| `litert-lm-gpu` | -0.5 % | -11.0 % | out |
| `litert-lm-npu` | +0.2 % | +2.6 % | +3.0 % |
| `llama.cpp` | out | out | +6.8 % |
| `llama.cpp-gpu` | out | -20.3 % | -20.7 % |

Back-to-back sets of runs agreed within 2 % on every counted row on both days. A day apart at the same hour, four
of the five rows moved by more than their own pair's same-night differences and by more than any of the four sets'
spreads, each in one direction, from -20 % to +6 %. The GPU row's spread passed 5 % in three of the four sets of runs after
the update, and the eight cold runs after run 1 in those four sets of runs each read lower than each of the four in the
2026-11-05 sets of runs. Within 2026-11-06, the pair at 18:39 and 18:55 and the pair at 21:32 and 21:46 agreed within 3 % on
each row counted in all four of those sets of runs. What moved the rows is not established: the 17:18 set of runs, taken before
the restart, read +28.4 % on the LiteRT-LM CPU row against 2026-11-05 21:42. In that set of runs both llama.cpp rows read
`out`, with `OneDriveSetup` and `TiWorker` near one core in those runs' `hostBefore.topProcesses`. The cold prefill
rate, which the tables leave out, moved as well: in the four sets of runs after the update, seven of the eight
`llama.cpp-gpu` runs after run 1 read 35.9 to 52.0 % below the lowest of that row's four on 2026-11-05 (the eighth read
2.6 % above their highest), and all eight `litert-lm-cpu` runs read 10.6 to 13.2 % above that row's highest, while its
decode fell. Peak memory (`arm_row`'s median for the set of runs) stayed within 2.4 % of either 2026-11-05 set of runs on the
LiteRT-LM GPU row and within 0.3 % on the other rows, in every set of runs. On this PC a row's figure from one set of runs
could differ on another day. Compare figures within a set of runs or across sets of runs
taken back to back.

Two more sets of runs, `2026-11-06-windows-cuda-s1` and `2026-11-06-windows-cuda`, included the additional CUDA row and ran
back to back at 00:02 and 00:19 JST on 2026-11-07 (2026-11-06 in UTC, the date of the records' `timestamp` and of their
names). Their `host.json` lists the 133 engine files from the seven sets of runs unchanged plus the 54 of
`<root>\engines\llama-cuda` (187 in all); the model files and the invocation were the same, and every run was clean and
quiet. From the first to the second, the cold decode median moved by -1.0 % on `litert-lm-cpu`, -0.7 % on
`litert-lm-npu`, +1.9 % on `llama.cpp-gpu` and +0.4 % on `llama.cpp-cuda` (cold spreads 4.26 and 0.58 %, 1.08 and
0.11 %, 2.16 and 3.34 %, 0.34 and 1.69 %). `litert-lm-gpu` read `out` in the first (13.88 %) and `llama.cpp` in both
(21.07 and 16.26 %), so those two rows have no change figure. During both sets of runs SSH sessions opened on the host about
17 times a minute (the host's `OpenSSH/Operational` log): two of them a minute were the executor's own poll (one every
30 s), the rest other SSH clients. In the llama.cpp CPU row, whose 16 threads (llama-cli's default here, "CPU threads"
above) take every logical CPU, the three runs during which three or four sessions opened read 9 to 19 % below the mean
of the three with two or none: six runs, a correlation, the cause not established. Keep other SSH clients off the host
during a set of runs.

Two more sets of runs, `2026-11-07-windows-qwen3-s1` and `2026-11-07-windows-qwen3`, added the Qwen3 rows to the benchmark
(21 rows, 63 runs each), back to back at 02:56 and 03:57 JST on 2026-11-07 (2026-11-06 in UTC, the date of the records'
`timestamp`). Their `host.json` lists the 187 engine files from the CUDA sets of runs unchanged; the sha256 of the ten model files,
read on the host before the first, equal the Hub's; the invocation was the Run section's, and every run was clean and
quiet. From the first to the second, the cold decode median of the 16 rows counted in both moved by -3.6 to +3.3 %
(Gemma 4 E2B's `litert-lm-gpu` -3.6 %, Qwen3 4B's `llama.cpp-gpu` +3.3 %, the other 14 within 2.3 %). Five rows read
`out` in one of the two: in the first, Qwen3 0.6B's `llama.cpp-cuda` (7.29 %) and Gemma 4 E2B's `llama.cpp` (11.63 %);
in the second, Qwen3 0.6B's `litert-lm-cpu` (5.40 %) and `llama.cpp` (12.61 %) and Qwen3 1.7B's `llama.cpp` (5.22 %).
Against the second set of CUDA runs, which started 3 h 38 min before the second of these the same night, Gemma 4 E2B's rows
moved by +5.1 % (`litert-lm-cpu`), -4.9 % (`litert-lm-gpu`), +0.7 % (`litert-lm-npu`), -2.7 % (`llama.cpp-gpu`) and
-1.0 % (`llama.cpp-cuda`); `llama.cpp` read `out` in the CUDA set of runs. During both sets of runs SSH sessions opened on the
host about twice a minute (the host's `OpenSSH/Operational` log), the executor's own poll, plus one every 5 minutes from
a reachability check on the driving machine. Beyond those, the minute the job for each set was staged (02:56 and 03:57)
had 14 and 12 sessions in all, one opened at 04:09 to rewrite the marker file (see Run), and one at 04:46 came from the
driving machine by a process not identified. In 78 of the 126 runs no session opened, in 38 one did, and in ten
LiteRT-LM CPU runs of 19 to 133 s two to six did.

Two more sets of runs, `2026-11-07-windows-e4b-s1` and `2026-11-07-windows-e4b`, ran the column with the Gemma 4 E4B rows
added (26 rows, 78 runs each), back to back at 06:51 and 08:10 JST on 2026-11-07 (in UTC, the date of the records'
`timestamp`, 2026-11-06 until 09:00 JST and 2026-11-07 for the second's last 38 records). Their `host.json` lists the
Qwen3 sets' 187 engine files unchanged. The sha256 values of the twelve model files, read on the host before the first set,
equal the Hub's; the invocation was the Run section's, and every run was clean and quiet. From the first to the second,
the cold decode median of the 21 rows counted in both moved by -2.5 to +3.7 % (Gemma 4 E4B's `litert-lm-gpu` -2.5 %,
Qwen3 0.6B's `litert-lm-cpu` +3.7 %, the other 19 within 3.1 %). Five rows read `out` in one or both: in the first,
Gemma 4 E2B's `litert-lm-gpu` (5.91 %) and Qwen3 1.7B's `llama.cpp` (10.67 %); in the second, Qwen3 0.6B's
`llama.cpp-cuda` (6.18 %) and `llama.cpp` (12.26 %); in both, Gemma 4 E4B's `llama.cpp` (11.17 and 12.83 %), whose
first run read 9.0 to 13.2 % above each of its other two in each set of runs. Against the second set of Qwen3 runs, which
started 4 h 13 min before the second of these, the 17 rows counted in both (the other four read `out` in one or both)
moved by -1.0 to +4.6 % (Gemma 4 E2B's `litert-lm-gpu` +4.6 %, the other 16 within 2.5 %). During both sets of runs SSH
sessions opened on the host about twice a minute, the executor's own poll, plus one every 5 minutes from the
reachability check. Beyond those, the minute the job for each set was staged (06:51 and 08:10) had 13 sessions each, and
one opened at 08:14 to rewrite the marker file. In 97 of the 156 runs no session opened, in 47 one did, and in twelve
LiteRT-LM runs of 27 to 135 s two to five did.

Two more sets of runs, `2026-11-07-windows-igpu-s1` and `2026-11-07-windows-igpu`, ran the five `adapter=igpu` rows alone
(a cells file of those five lines, 15 runs each), back to back at 13:26 and 13:43 JST on 2026-11-07. Their `host.json`
lists the E4B sets' 187 engine files unchanged. The five model files' sha256 values (read on the host beforehand) equal
the Hub's, and every run was clean and quiet. Every record's `gpuAdapter` and every run's `Selected adapter:` line show
`Intel(R) Graphics` with `adapterType=Integrated GPU`; every `gpuPreference` reads `GpuPreference=1;`. Each job removed
the preference value after every run and, at its end, the ten cache files its runs wrote. From the first to the second,
the cold decode median moved by +0.2 % on Qwen3 1.7B (cold spreads 0.18 and 0.52 %), -1.0 % on Qwen3 4B (3.83 and
1.96 %) and +14.9 % on Gemma 4 E2B (0.27 and 0.03 %); what moved the E2B row is not established. Qwen3 0.6B read `out`
in both (36.16 and 60.32 %), Gemma 4 E4B in the second (7.06 %). SSH sessions opened about twice a minute (the
executor's poll) plus one every 5 minutes: none during 11 of the 30 runs, one during 17, two during the other two.

Four more sets covered Gemma 4 E2B's five rows (a cells file of those five lines, 15 runs each) back to back at 16:17,
16:32, 16:46 and 17:02 JST on 2026-11-07, alternating the executor's two ways of waiting for the job:
`2026-11-07-windows-wait-poll-1` and `2026-11-07-windows-wait-poll-2` with its earlier wait, a new SSH connection every
30 s that read `job.log` and `job.done`, and `2026-11-07-windows-wait-session-1` and `2026-11-07-windows-wait-session-2`
with the one session of the Run section. Their `host.json` lists the 187 engine files from the `adapter=igpu` sets of runs
unchanged, and every run was clean and quiet. In the two sets of runs that polled over SSH the executor opened 39 and 41 SSH connections, 5
and 6 of them during runs. In the two sets of runs that reused an SSH connection it opened 10 each, none during a run: nine before the first run,
which stage and start the job and open the wait's session, and one after the last, which copies the logs. The wait's
session stayed open until the job ended (816 and 786 s), and its loop's process used 0.69 and 0.64 s of CPU. The other
sessions that opened during a run, one in each of the first, second and fourth sets of runs, came from the reachability
check. The cold decode medians of `litert-lm-cpu` and `litert-lm-npu`, counted in all four sets of runs, and of `llama.cpp`,
counted in the last three, each stayed within 2.2 %. Where the wait changed from one set of runs to the next they moved by
-0.93 to +1.91 %, and between the two sets of runs that used the same wait by +0.97 to +2.16 %. In the first set of runs a connection
of the poll opened 5.3 s into `llama.cpp`'s second run of 6.8 s, which read 5.5 % below the mean of the set's other
two and put the row's cold spread at 6.17 % (`out`); the other eleven `llama.cpp` runs, none with a connection, lay
within 2.5 % of one another. The GPU rows read `out` with either wait: `litert-lm-gpu` in the second and third sets of runs
(8.26 and 12.28 %), `llama.cpp-gpu` in the first, second and fourth (12.15, 10.82 and 12.61 %). Of `llama.cpp-gpu`'s
second and third runs, the three that took about 4.2 s, ending before the job's first reading inside a run at 5 s (the
CPU counters, and `nvidia-smi` on a GPU row), read 9.0 to 14.0 % above the five that took about 6.3 s, each with one
such reading; what makes the difference is not established.

Four more sets covered Gemma 4 E2B's four GPU rows (a cells file of those four lines, 20 runs each) back to back at
18:17, 18:37, 18:54 and 19:12 JST on 2026-11-07, alternating the job's NVIDIA reads while a GPU row's engine ran:
`2026-11-07-windows-gpuread-on-1` and `2026-11-07-windows-gpuread-on-2` with one every 5 s, the job's default until
then, and `2026-11-07-windows-gpuread-off-1` and `2026-11-07-windows-gpuread-off-2` with none
(`BENCH_WINDOWS_GPU_SAMPLE_SECONDS=0`). Their `host.json` lists the same 187 engine files as the
`2026-11-07-windows-wait-*` sets of runs above, and every run was clean and quiet. The sets with sampling enabled took 31 and 24 reads
inside runs: 48 of the 55 took 36 to 77 ms (`gpuSampleWindows`), five 82 to 388 ms, and the two longest 0.86 s, each in
a row's first run. No read fell inside the cold conversation's decode of a counted `litert-lm-gpu` or `llama.cpp-gpu`
run (the closest two, both `llama.cpp-gpu`'s, started 0.03 and 0.04 s after the decode's last line, on the engine log's
clock); `litert-lm-gpu-igpu`'s 5 s read fell inside its cold prefill in all eight counted runs and its 10 s read within
the last 0.3 s of its cold decode in five; `llama.cpp-cuda`'s runs all ended before 5 s, so neither of its arms took
one, and it read `out` in the first set of runs (10.10 %). Where the reads changed from one set of runs to the next, the cold
decode medians of the rows whose cold spread stayed within 5 % in both sets of runs moved by -1.34 to +2.17 %, and between
the two sets of runs of the same arm by -1.11 to +0.82 %; `llama.cpp-cuda`, with no read in either arm (the control), moved
by -0.12 and +0.94 % where the reads changed. `litert-lm-gpu-igpu` read 2.17 % higher in `-off-1` than in `-on-1` and
1.34 % lower in `-on-2` than in `-off-1`, and `-off-2` reads `out` (13.02 %), its median 3.02 % below that of `-on-2`.
Of `llama.cpp-gpu`'s counted runs, the 14 that took 5.7 to 8.4 s, seven with a read and seven without, lay within 3.2 %
of one another; of the two that ended before 5 s, neither with a read, the one of 4.2 s (in `-on-2`) read 12.8 % above
their median and the one of 4.7 s (in `-off-1`) 1.4 % above it. So the `nvidia-smi` read at 5 s is not what sets the
4.2 s runs of the `2026-11-07-windows-wait-*` sets of runs apart; the CPU counter read at 5 s stayed in both arms and is not
tested here. `litert-lm-gpu`'s warm decode median (the median of its five runs' second conversations, run 1's included)
read 2.64 % higher in `-off-1` than in `-on-1`, 3.27 % lower in `-on-2` than in `-off-1` and 3.66 % higher in `-off-2`
than in `-on-2`, against -0.71 and +0.27 % between the two sets of runs of the same arm (over runs 2 to 5 alone +1.81, -3.09
and +2.53 %, against -1.34 and -0.64 %), though in those runs each read started 0.13 to 0.25 s after the engine logged
that conversation's output, the decode's end (in `-on-1`'s run 1, the row's first process, one fell inside it); what
makes that difference is not established. Since then the job takes no read while the engine runs unless asked (Run).

Eight more sets tested two of Gemma 4 E2B's GPU rows at a time (a cells file of those two lines, runs=5, 10 runs
each) in four back-to-back pairs on 2026-11-08 JST (2026-11-07 in UTC, the date of the records' `timestamp` and of
their names). Each pair is one set of runs with the wait disabled, using the job as of commit 54a835f8, which starts the engine with no wait
after the read before a GPU row's run (`before.gpu`), and one set of runs using the job that waits 2 s after that read
before it starts the engine (Run): `litert-lm-gpu` and `llama.cpp-gpu` in `2026-11-07-windows-gpuwait-off-a1` and
`-on-a1` at 01:47 and 01:56, then in `-on-a2` and `-off-a2` at 03:58 and 04:07; `litert-lm-gpu-igpu` and
`llama.cpp-cuda` in `-off-b1` and `-on-b1` at 06:04 and 06:13, then in `-on-b2` and `-off-b2` at 06:50 and 07:00.
Their `host.json` lists the same 187 engine files as the `2026-11-07-windows-gpuread-*` sets of runs, every run was clean
and quiet, and no run took a GPU read while its engine ran. In the sets with the wait enabled, each run's `gpuReadToStartSeconds`
reads 1.996 to 2.080 s on the NVIDIA rows and 2.372 to 2.477 s on `litert-lm-gpu-igpu`, whose job also reads Windows'
GPU Engine counters and sets the tool's GPU preference in that time; the host logs for the sets with the wait disabled have no such key. One
SSH connection opened during a run, 1.4 s into `-on-a1`'s fourth `litert-lm-gpu` run, from the driving machine's
reachability check (one every 5 minutes).

Compared with the set that skipped the wait, the set that waited measured `litert-lm-gpu`'s cold decode median 24.7 and 27.2 % lower
and its warm decode median 8.1 and 4.4 % higher, all four sets of runs `out` (cold spreads 34.74 and 27.25 % off, 11.62
and 10.90 % on); `llama.cpp-cuda`'s cold decode median 13.6 and 11.1 % lower (cold spreads 7.24 and 1.11 % off, the
first `out`, 2.63 and 3.26 % on); `llama.cpp-gpu`'s cold decode median 2.7 % lower and 0.4 % higher (cold spreads
4.81 and 3.29 % off, 1.65 and 1.77 % on); and `litert-lm-gpu-igpu`'s 1.6 and 3.6 % lower, all four sets of runs `out`
(cold spreads 17.00 and 26.25 % off, 11.73 and 12.82 % on). The cold prefill medians read lower in every pair: 27.9
and 32.4 % on `litert-lm-gpu`, 4.1 and 10.8 % on `llama.cpp-gpu`, 14.8 and 10.1 % on `litert-lm-gpu-igpu`, and 46.8
and 48.0 % on `llama.cpp-cuda`. Each of `llama.cpp-cuda`'s eight counted runs in the sets that skipped the wait measured its cold
decode above each of the eight in the sets that waited. In each of its two sets that skipped the wait, one of `litert-lm-gpu`'s four
counted runs read its cold decode 29.0 and 25.8 % below the median of the other three, in each the run whose engine's
`Selected adapter:` line came latest after its first log line (1.54 and 0.87 s, against 0.46 to 0.51 s in the other
six); in the sets that waited, that line came at 1.20 to 1.27 s in all eight counted runs. In each of its two sets that skipped the wait
one of `llama.cpp-gpu`'s four counted runs read its cold prefill 64.0 and 74.9 % above the median of the other three;
in the sets that waited, none measured it more than 5.0 % above the median for its set. Since then the job waits 2 s after the
read before it starts a GPU row's engine (Run).

Two more sets covered only Gemma 4 E2B's `litert-lm-gpu` row (a cells file of that one line, runs=5) with the job's
2 s wait: `2026-11-08-windows-gpuwait-on-c1` and `2026-11-08-windows-gpuwait-on-c2`, at 12:08 and 12:18 JST on
2026-11-08, with five runs of the same engine and model outside the job between them (diagnostic runs, not records).
`BENCH_WINDOWS_MODEL_DIR` named a folder of its own that held the column's model file by a second path (an NTFS hard
link to the file in the default model folder, `%USERPROFILE%\models`: the same file, so the same bytes), so that the
job's cache purge and the runs' cache writes touched only that folder. Each job removed the model's two GPU cache files
it found there (12 and 742 MB) before its first run; in each set of runs run 1 started with none and wrote them (its host
log's `gpuCacheWrite` reads true), and runs 2 to 5 started with them in place (false). Their `host.json` lists the
same 187 engine files as the `2026-11-07-windows-gpuwait-*` sets of runs, every run was clean and quiet, no run took a GPU
read while its engine ran, no SSH connection opened during a run (`sshConnections`), and every run's
`gpuReadToStartSeconds` reads 1.996 to 2.041 s.
`litert-lm-gpu` read `out` in both (cold spreads 11.04 and 6.04 %): the cold decode of 128 tokens took 1.506 to 1.678 s
in the four counted runs of the first set and 1.494 to 1.587 s in the second's, and in all eight the engine's `Selected
adapter:` line came 1.21 to 1.30 s after its first log line (1.20 to 1.27 s in `-on-a1` and `-on-a2`). Its warm decode
medians (the five runs' second conversations, run 1's included) lay 0.05 % apart, with warm spreads of 8.51 and
12.10 %. This row read `out` in all four sets with the wait enabled (cold spreads 11.62, 10.90, 11.04 and 6.04 %). What
moves its cold decode from run to run with the wait is not established.

Five more sets each covered one model's four GPU rows in the column (a cells file of that model's four GPU lines of
`matrices/dashboard-windows-v1.cells`, runs=3, 12 runs each) with the job's 2 s wait, on 2026-11-08 JST:
`2026-11-08-windows-gpu-q06` (Qwen3 0.6B) at 14:57, `-q17` (Qwen3 1.7B) at 16:00, `-e2b` (Gemma 4 E2B) at 16:12, `-q4b`
(Qwen3 4B) at 16:51 and `-e4b` (Gemma 4 E4B) at 17:58. The 20 GPU configurations in the Windows dashboard showed these results until the sets of runs below.
As in `-on-c1` and `-on-c2`, `BENCH_WINDOWS_MODEL_DIR` named a folder of its own that held the ten model files of these
rows by a second path (NTFS hard links to the files in `%USERPROFILE%\models`); the ten files' sha256, read on the
machine after the first set of runs, equal the ones the Hub lists for them. Their `host.json` lists the same 187 engine
files as `-on-c2`, every run was clean and quiet, no run took a GPU read while its engine ran, and every run's
`gpuReadToStartSeconds` reads 1.997 to 2.044 s on the NVIDIA rows and 2.369 to 2.404 s on `litert-lm-gpu-igpu`. In each
set, run 1 of each LiteRT-LM row started without the model's GPU cache files and wrote them (`gpuCacheWrite` true;
before the `litert-lm-gpu-igpu` row's run 1 the job removed the two the NVIDIA row had written, `gpuCachePurge`, and at
the job's end the two that row wrote), and runs 2 and 3 started with them in place (false). Three SSH connections opened
during runs, each from the driving machine's reachability check (one every 5 minutes): 10.6 s into `-q4b`'s second
`litert-lm-gpu-igpu` run, 3.9 s into its first `llama.cpp-cuda` run (the row's first process, not counted) and 0.4 s
before the job launched the engine of `-e4b`'s second `llama.cpp-gpu` run (`atSeconds` -0.4; the record counts it). Each
of the two counted runs read the lower cold decode of its row's two counted runs, and both rows read `out`; the four
other cells that read `out` (below) had no connection in their runs, so whether a connection moved a run is not
established.

For Qwen3 and Gemma 4 E4B, the dashboard previously showed results from `2026-11-07-windows-e4b`
(`2026-11-07-windows-igpu` on `litert-lm-gpu-igpu`), a day earlier and without the wait, and for Gemma 4 E2B `-on-c2` on
`litert-lm-gpu` (with the wait, about four hours earlier), `-off-a2` on `llama.cpp-gpu` and `-off-b2` on
`litert-lm-gpu-igpu` and `llama.cpp-cuda` (without it, about 12 and 9 hours earlier). Against it, the cold decode median
moved by -12.07 to +0.30 % in the 11 cells whose cold spreads stayed within 5 % in both: on `litert-lm-gpu` by -3.45,
+0.30 and +0.24 % (Qwen3 1.7B, Qwen3 4B, Gemma 4 E4B), on `litert-lm-gpu-igpu` by -0.51 % (Qwen3 1.7B), on
`llama.cpp-gpu` by -1.26, -11.96 and -0.30 % (Qwen3 0.6B, Qwen3 1.7B, Gemma 4 E2B) and on `llama.cpp-cuda` by -2.08,
-12.07, -5.93 and -2.14 % (Qwen3 1.7B, Gemma 4 E2B, Qwen3 4B, Gemma 4 E4B). Six cells read `out` in the new sets of runs:
Qwen3 0.6B's `litert-lm-gpu` (cold spread 21.59 %) and `llama.cpp-cuda` (5.87 %), Qwen3 4B's `litert-lm-gpu-igpu` (12.02
%) and `llama.cpp-gpu` (20.39 %), and Gemma 4 E4B's `litert-lm-gpu-igpu` (9.29 %) and `llama.cpp-gpu` (18.04 %); five
had read `out` in the set of runs before: Qwen3 0.6B's `litert-lm-gpu-igpu` and `llama.cpp-cuda`, Gemma 4 E2B's
`litert-lm-gpu` and `litert-lm-gpu-igpu`, and Gemma 4 E4B's `litert-lm-gpu-igpu` (two cells, Qwen3 0.6B's
`llama.cpp-cuda` and Gemma 4 E4B's `litert-lm-gpu-igpu`, read `out` in both). The cold prefill medians, which the spread
rule does not gate, moved by -47.27 to +29.70 % over the 20 cells. The wait alone can lower a GPU configuration's result in a later
set of runs on the same machine (the eight `2026-11-07-windows-gpuwait-*` sets of runs above); how much of each difference
the wait, the day or anything else made is not established.

Three more sets of runs retook, once each, the six cells that read `out` in those five, under a rule set before they ran:
one retake per cell, runs=3, and the retake becomes the cell's latest set of runs whatever its spread reads, with no second
retake on its spread. Each ran only one model's two `out` rows (a cells file of those two lines of
`matrices/dashboard-windows-v1.cells`, in that order, 6 runs and 9 records), so each `litert-lm-gpu-igpu` row ran first
in its set of runs, where in the five it ran after the model's `litert-lm-gpu` row. They ran with the job's 2 s wait, on
2026-11-09 JST: `2026-11-08-windows-gpu-q06-r2` (Qwen3 0.6B's `litert-lm-gpu` and `llama.cpp-cuda`) at 00:15 and
`-q4b-r2` (Qwen3 4B's `litert-lm-gpu-igpu` and `llama.cpp-gpu`) at 00:20 in one hold of the machine, and `-e4b-r2`
(Gemma 4 E4B's `litert-lm-gpu-igpu` and `llama.cpp-gpu`) at 01:34 in a second, there being less time left in the first
hold than that set of runs needed (each is named for the UTC date of its records). As in the five, `BENCH_WINDOWS_MODEL_DIR`
named a folder of its own that held the six model files of these rows by a second path, and their sha256, read on the
machine at the start of each hold, equal the ones the Hub lists for them. Their `host.json` lists the same 187 engine
files as `-on-c2`, every run was clean and quiet, no run took a GPU read while its engine ran, and every run's
`gpuReadToStartSeconds` reads 1.998 to 2.040 s on the NVIDIA rows and 2.373 to 2.442 s on `litert-lm-gpu-igpu`. Run 1 of
each LiteRT-LM row started without the model's GPU cache files and wrote them, and runs 2 and 3 started with them in
place. Two SSH connections opened during runs, both from the driving machine's reachability check (one every 5 minutes):
30.1 s into `-q4b-r2`'s second `litert-lm-gpu-igpu` run and 8.9 s into `-e4b-r2`'s third; the first of these runs read
the lower cold decode of its row's two counted runs, the second the higher.

| cell | cold spread, the earlier set of runs | cold spread, the retake |
|---|---|---|
| Qwen3 0.6B `litert-lm-gpu` | 21.59 % | 1.08 % |
| Qwen3 0.6B `llama.cpp-cuda` | 5.87 % | 1.80 % |
| Qwen3 4B `litert-lm-gpu-igpu` | 12.02 % | 10.38 % |
| Qwen3 4B `llama.cpp-gpu` | 20.39 % | 22.88 % |
| Gemma 4 E4B `litert-lm-gpu-igpu` | 9.29 % | 3.69 % |
| Gemma 4 E4B `llama.cpp-gpu` | 18.04 % | 0.00 % |

Four of the six read within 5 % in the retake, and the column shows their retake without the column's spread mark;
Qwen3 4B's two cells read `out` again, and the column shows their retake with it (`⚠ N%`, N the cold spread). Since
every one of these cells read `out` in its earlier set of runs, no change of a cold decode median is given against it (as
above, a median is compared only where both sets of runs stayed within 5 %). The cold prefill medians, which the spread
rule does not gate, moved by -32.90 to +30.77 % against the earlier sets of runs.

Three more sets covered the same five Gemma 4 E2B rows as the seven sets above (a cells file of those five lines of
`matrices/dashboard-windows-v1.cells`, runs=3, 15 runs each), at the hour of the two pairs above:
`2026-11-08-windows-drift4-s1` at 21:27 JST on 2026-11-08, with the job and the executor as of commit 54b5940c, and
`2026-11-10-windows-drift4-s1` and `2026-11-10-windows-drift4` back to back at 21:27 and 21:41 JST on 2026-11-10,
with those as of commit 1289e714 and `BENCH_WINDOWS_ENGINE_QOS=off` (the 2026-11-08 set of runs was the first of a pair
whose second did not start: the first ran longer than the time left before the machine's reservation ended at 21:57).
As in the earlier sets used for comparison, the job did not set High QoS on the engine processes (Run: `off`; each
2026-11-10 record's `conditions.engineQos` reads `mode` `off`, `state` `none`) and its quiet gate read the `_Total`
`% Processor Time` counter (the earlier job of the Run section; the records carry no `hostBefore.processorTimePercent`).
Since those seven sets of runs were taken, the executor waits for the job in one SSH session instead of a new connection
every 30 s, the job takes no NVIDIA read while a GPU row's engine runs and waits 2 s after its read before it starts a
GPU row's engine (`gpuReadToStartSeconds` 1.998 to 2.015 s on `litert-lm-gpu` and `llama.cpp-gpu`, 0.002 to 0.057 s on
the other three rows), and the records carry `sshConnections` and `hostCpu`.

No record or host log carries MSI Center's mode (Run); it was read on the machine. None of these sets ran on
2026-11-09. MSI Center was set to Extreme Performance (`Mode` 1 in the 21:06 read) at 20:12 JST on 2026-11-09, and at
21:06 that evening Windows' power mode overlay
(`ActiveOverlayAcPowerScheme` and `ActiveOverlayDcPowerScheme` under
`HKLM\SYSTEM\CurrentControlSet\Control\Power\User\PowerSchemes`) read Best Performance
(`ded574b5-45a0-4f42-8737-46345c09c238`). MSI Center was set to Balanced
in its window at 20:42 JST on 2026-11-10 and the desktop locked; at the hold's start, right before the first set of runs
and after the second, MSI Center's `User Scenario` `Mode` value read 2, as it had on 2026-11-07, and the overlay read
none (all zeros), as it had in every read from 17:17 JST on 2026-11-06 to 14:36 on 2026-11-07, one of them at 21:25 on
2026-11-06, seven minutes before `2026-11-06-windows-drift3-s1`. Neither was read on 2026-11-05 or 2026-11-08. In all
of the sets compared here, the desktop was locked and the machine was in Modern Standby (the idle state the
Kernel-Power log names, entered on `Idle Timeout`; the job ran on through it), as Windows' Kernel-Power and Winlogon
events show.

As in `-on-c1` and `-on-c2`, `BENCH_WINDOWS_MODEL_DIR` named a folder of its own that held the three model files by a
second path (NTFS hard links to the files in `%USERPROFILE%\models`); the files' sha256, read on the machine before each
night's first set of runs, equal the Hub's. Their `host.json` lists the same 187 engine files as `-on-c2`, the seven
sets of runs accounting for 133 of those files with the same sha256; every run was clean and quiet, no LiteRT-LM cache was present at a
set's start (the job removes any it finds; the two `-s1` sets of runs found none), and one SSH connection opened during
a run, from the driving machine's reachability check (one every 5 minutes): 7.6 s into `2026-11-10-windows-drift4-s1`'s
third `litert-lm-cpu` run, which read the higher cold decode of its row's two counted runs.

The 2026-11-10 pair set against the two pairs above (the four differences: each 2026-11-10 set of runs against each
set of runs of the other pair):

| row | n | same night, 2026-11-10 | against the 2026-11-06 pair, four differences | against the 2026-11-05 pair, four differences | cold spread, 21:27 and 21:41 |
|---|---|---|---|---|---|
| `litert-lm-cpu` | 2 | +0.1 % | -0.4 % (all four) | -13.4 to -14.0 % | 0.28, 0.06 % |
| `litert-lm-gpu` | 2 | -0.7 % | out | -35.1 to -36.7 % | 0.79, 2.84 % |
| `litert-lm-npu` | 2 | -0.6 % | -0.1 to +0.6 % | +1.6 to +2.4 % | 0.00, 1.28 % |
| `llama.cpp` | 3 | +0.8 % | -0.3 to +1.1 % | +5.3 to +6.8 % | 0.80, 1.32 % |
| `llama.cpp-gpu` | 2 | 0.0 % | -1.0 to -2.8 % | -20.9 to -21.2 % | 1.13, 0.40 % |

On the two CPU rows and the NPU row, the four differences against the 2026-11-06 pair stayed within the larger of two
thresholds defined before these runs, the two pairs' same-night differences and the cold spreads of the four sets (1.55,
1.28 and 3.21 % on
`litert-lm-cpu`, `litert-lm-npu` and `llama.cpp`), and the four against the 2026-11-05 pair passed both bars (0.69 and
1.74, 0.60 and 1.28, 0.80 and 1.69 %, in the same order), each in the direction the 2026-11-06 pair had moved from the
2026-11-05 one: on those three rows the 2026-11-10 pair read at the level of 2026-11-06, not of 2026-11-05. The two GPU
rows ran with the job's 2 s wait after the NVIDIA read in the 2026-11-10 pair and without it in the other two (Run), so
their differences carry that change as well. `2026-11-08-windows-drift4-s1`, with no pair of its own, read within 1.2 %
of each 2026-11-06 and 2026-11-10 set of runs on those three rows (its `litert-lm-gpu` row read `out`, cold spread
9.19 %). Peak memory for the 2026-11-10 sets of runs stayed within 1.1 % of the 2026-11-05 21:42 and 2026-11-06 21:46
sets of runs on every row. What keeps the three rows at the 2026-11-06 level is not established: between the pairs the
night, the job and the executor (Run) and how much of the machine's mode was read (Mode and overlay before and after
the 2026-11-10 pair, the overlay alone before the 2026-11-06 pair, nothing for the 2026-11-05 pair) all differ.

Ten more sets of runs, `2026-11-10-windows-qos-q06-litert`, `-q06-llama`, `-q17-litert`, `-q17-llama`, `-e2b-litert`,
`-e2b-llama`, `-q4b-litert`, `-q4b-llama`, `-e4b-litert` and `-e4b-llama`, took every cell of the column again with
the job and the executor of commit 9ffa57be: the job sets High QoS on each engine process (its default; Setup and Run)
and its quiet gate reads the CPU time of all processes, not the `_Total` `% Processor Time` counter (Run). Each ran
one model's LiteRT-LM rows (`-litert`) or llama.cpp rows (`-llama`), those lines of
`matrices/dashboard-windows-v1.cells` in that file's order, runs=3, 93 runs and 141 records in all. They ran from 23:13
JST on 2026-11-10 to 00:51 JST on 2026-11-11 (2026-11-10 in UTC, the date of their names), in five holds of the machine
of at most 30 minutes each, no set of runs crossing a hold. At each
hold's start the model files' sha256, read on the machine, equal the Hub's, and at each hold's start and end MSI
Center's scenario read Balanced (User Scenario Mode 2, the power mode overlay all zeros) with the desktop locked. Their
`host.json` lists the same 187 engine files as `-on-c2`; every run was clean and quiet, and every record carries
`conditions.engineQos` with mode `on` and state `high`, set 0.056 to 0.437 s after the engine process started. Each GPU
row's run started 1.998 to 2.025 s after the NVIDIA read on the NVIDIA rows and 2.358 to 2.408 s after it on
`litert-lm-gpu-igpu` (the job's 2 s wait, which the earlier runs for each GPU configuration below also used). Two SSH
connections opened during runs: 0.4 s into `-e2b-litert`'s second `litert-lm-gpu-igpu` run and 1.8 s into
`-e4b-llama`'s third `llama.cpp-cuda` run. These sets of runs differ from the ones before them in the job's High QoS (the
earlier sets of runs ran the job before `-EngineQos`, except `2026-11-10-windows-drift4`, which ran it with `off`), in
the quiet gate, in the day (`2026-11-10-windows-drift4` ran the same night, about two hours earlier) and in which rows
shared a set of runs. The eight cells set against `2026-11-07-windows-e4b` also differ in the executor's wait for the
job (a new SSH connection every 30 s then, one session held open now) and in the job's reads of the logical
processors' counters every 5 s while the engine runs (`hostCpu`; Run). Which of these moved a cell is not established.

Each cell's change from its previous set of runs, its latest before these ten (each set of runs stands alone, never pooled):
the cold decode median where both sets of runs' cold spread stayed within 5 %
(`out` where either passed it), and the cold prefill median for every cell, which the spread rule does not gate:

| cell | previous set of runs | cold spread, previous / this | cold decode | cold prefill |
|---|---|---|---|---|
| Qwen3 0.6B `litert-lm-cpu` | `2026-11-07-windows-e4b` | 2.60 % / 0.86 % | +122.69 % | -3.20 % |
| Qwen3 0.6B `litert-lm-gpu` | `2026-11-08-windows-gpu-q06-r2` | 1.08 % / 0.41 % | -1.43 % | -0.16 % |
| Qwen3 0.6B `litert-lm-gpu-igpu` | `2026-11-08-windows-gpu-q06` | 0.20 % / 0.06 % | +0.68 % | -0.53 % |
| Qwen3 0.6B `llama.cpp` | `2026-11-07-windows-e4b` | 12.26 % (out) / 1.95 % | out | +7.95 % |
| Qwen3 0.6B `llama.cpp-gpu` | `2026-11-08-windows-gpu-q06` | 0.15 % / 0.04 % | -0.96 % | -9.98 % |
| Qwen3 0.6B `llama.cpp-cuda` | `2026-11-08-windows-gpu-q06-r2` | 1.80 % / 0.78 % | -3.05 % | +12.00 % |
| Qwen3 1.7B `litert-lm-cpu` | `2026-11-07-windows-e4b` | 0.20 % / 1.78 % | +82.35 % | -1.29 % |
| Qwen3 1.7B `litert-lm-gpu` | `2026-11-08-windows-gpu-q17` | 0.46 % / 2.56 % | +128.73 % | +185.85 % |
| Qwen3 1.7B `litert-lm-gpu-igpu` | `2026-11-08-windows-gpu-q17` | 0.55 % / 1.64 % | +44.29 % | +325.96 % |
| Qwen3 1.7B `llama.cpp` | `2026-11-07-windows-e4b` | 2.53 % / 1.23 % | +2.35 % | +2.87 % |
| Qwen3 1.7B `llama.cpp-gpu` | `2026-11-08-windows-gpu-q17` | 1.33 % / 1.02 % | +15.45 % | -3.09 % |
| Qwen3 1.7B `llama.cpp-cuda` | `2026-11-08-windows-gpu-q17` | 0.07 % / 1.41 % | -1.41 % | +4.48 % |
| Gemma 4 E2B `litert-lm-cpu` | `2026-11-10-windows-drift4` | 0.06 % / 0.00 % | +64.82 % | -0.17 % |
| Gemma 4 E2B `litert-lm-gpu` | `2026-11-10-windows-drift4` | 2.84 % / 0.26 % | +58.89 % | +25.90 % |
| Gemma 4 E2B `litert-lm-gpu-igpu` | `2026-11-08-windows-gpu-e2b` | 1.64 % / 3.03 % | +31.11 % | +27.80 % |
| Gemma 4 E2B `litert-lm-npu` | `2026-11-10-windows-drift4` | 1.28 % / 0.30 % | +0.68 % | +2.92 % |
| Gemma 4 E2B `llama.cpp` | `2026-11-10-windows-drift4` | 1.32 % / 12.47 % (out) | out | +0.72 % |
| Gemma 4 E2B `llama.cpp-gpu` | `2026-11-10-windows-drift4` | 0.40 % / 0.26 % | +27.69 % | +127.66 % |
| Gemma 4 E2B `llama.cpp-cuda` | `2026-11-08-windows-gpu-e2b` | 2.96 % / 0.94 % | +16.63 % | +95.56 % |
| Qwen3 4B `litert-lm-cpu` | `2026-11-07-windows-e4b` | 0.38 % / 2.66 % | +114.67 % | +188.98 % |
| Qwen3 4B `litert-lm-gpu` | `2026-11-08-windows-gpu-q4b` | 0.03 % / 2.59 % | +58.15 % | +188.22 % |
| Qwen3 4B `litert-lm-gpu-igpu` | `2026-11-08-windows-gpu-q4b-r2` | 10.38 % (out) / 0.24 % | out | +68.08 % |
| Qwen3 4B `llama.cpp` | `2026-11-07-windows-e4b` | 1.48 % / 1.11 % | -0.37 % | +0.40 % |
| Qwen3 4B `llama.cpp-gpu` | `2026-11-08-windows-gpu-q4b-r2` | 22.88 % (out) / 32.24 % (out) | out | +51.89 % |
| Qwen3 4B `llama.cpp-cuda` | `2026-11-08-windows-gpu-q4b` | 0.78 % / 2.53 % | +2.23 % | -11.18 % |
| Gemma 4 E4B `litert-lm-cpu` | `2026-11-07-windows-e4b` | 0.66 % / 1.04 % | +90.88 % | +0.89 % |
| Gemma 4 E4B `litert-lm-gpu` | `2026-11-08-windows-gpu-e4b` | 4.80 % / 0.78 % | +28.82 % | +228.03 % |
| Gemma 4 E4B `litert-lm-gpu-igpu` | `2026-11-08-windows-gpu-e4b-r2` | 3.69 % / 1.45 % | +25.48 % | +101.59 % |
| Gemma 4 E4B `llama.cpp` | `2026-11-07-windows-e4b` | 12.83 % (out) / 0.47 % | out | +30.62 % |
| Gemma 4 E4B `llama.cpp-gpu` | `2026-11-08-windows-gpu-e4b-r2` | 0.00 % / 0.18 % | +13.36 % | +72.01 % |
| Gemma 4 E4B `llama.cpp-cuda` | `2026-11-08-windows-gpu-e4b` | 1.39 % / 1.69 % | +5.96 % | +83.49 % |

Twenty-six cells were compared on decode. Their cold decode medians moved by +64.82 to +122.69 % on the five
`litert-lm-cpu` cells, -1.43 to +128.73 % on the five `litert-lm-gpu` cells, +0.68 to +44.29 % on the four
`litert-lm-gpu-igpu` cells compared, +0.68 % on `litert-lm-npu`, -0.37 and +2.35 % on the two `llama.cpp` cells
compared, -0.96 to +27.69 % on the four `llama.cpp-gpu` cells compared and -3.05 to +16.63 % on the five
`llama.cpp-cuda` cells. Two cells read `out` in these sets of runs (Gemma 4 E2B's `llama.cpp`, 12.47 %, and Qwen3 4B's
`llama.cpp-gpu`, 32.24 %) and four read `out` in their previous set of runs; the cold prefill medians moved by -11.18 to
+325.96 % over the 31 cells. Since these ten, `render_leaderboard.latest_session` gives one of them for every cell of
the column.
