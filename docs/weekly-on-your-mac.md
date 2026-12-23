# The weekly comparison on your Mac

Your Mac measures LiteRT-LM, llama.cpp and MLX (Swift package) on the same models at the same bits, once a week, at
night. Nothing is built: the benchmark program and the model files are downloaded and checked. No row of MLX's Python
package (mlx-lm) is in this repository yet.

## Switch it on and off

You need a Mac with Apple silicon and macOS 27 or newer.

```bash
cp cloud-week.example.json cloud-week.json      # then set "devices": ["this-mac"]
./bench cloud-week --install-schedule           # on
./bench cloud-week --remove-schedule            # off
```

With only `"this-mac"` in `devices`, the week needs no cloud project and costs nothing. `--install-schedule` prints the
one file it writes, the time it starts, and the command that shows the last run. It asks nothing and needs no
administrator. If a system of your own already starts your Macs, you do not need this schedule: take the published
programs (`releases/index.json`) and the list (`matrices/mac-weekly-v1.cells`), and start them your way.

The Mac must be on, plugged in and logged in at that time. A Mac that sleeps at night can wake itself:
`sudo pmset repeat wakeorpoweron MTWRFSU 00:55:00`. A Mac holds one repeating wake-up, so this replaces one of your own
(`pmset -g sched` shows it). On its battery a Mac is neither kept awake nor measured. Do not keep the checkout in Desktop,
Documents or Downloads: macOS keeps programs that start by themselves out of these folders.

`--remove-schedule` takes out the nightly start and nothing else. It prints what is left, each with its command: the
wake-up (`sudo pmset repeat cancel`, which also cancels one of your own), up to 200 GB of model files, the benchmark
programs, the work folder and the log.

The first night downloads the model files, which can take most of it. To see what your Mac would run, and to download by
day:

```bash
./bench cloud-week --dry-run
./bench cloud-week --fetch
```

To stop a run that is going on: `kill $(cat ~/.cache/edge-llm-bench/week/running)`. The engine ends too, and the models
that were finished keep their results.

## What your Mac measures

The list is `matrices/mac-weekly-v1.cells`. It holds one job for each model, and it grows when a
model is added to this repository ([docs/model-list.md](model-list.md)). A job has three tasks:

1. exactly 1,024 tokens in and 256 out, in each runtime's own benchmark mode,
2. a real text of that length,
3. a short question, about 20 tokens in and up to 128 out.

Each is one warm-up run and three counted runs, and the runtimes take turns.

The page puts two runtimes in order only where both were timed in the same state. In task 1 the Mac program of
19 December 2026 (LiteRT-LM v0.21.0) loads the model again for every run of LiteRT-LM, and the other runtimes keep it
loaded. So the page shows the numbers of task 1 and gives no order between LiteRT-LM and the others.

Your Mac starts at the top and leaves out what does not fit:

- **Memory.** A runtime may hold at most three quarters of the Mac's memory, by what it held in our records. Without a
  record, its file may take up to 60 % of the memory (`memory_share`).
- **Disk.** The model files of a week take at most 200 GB (`disk_gb`).
- **Time.** The launches take at most 6 hours (`hours`), without downloads and waiting. The first week uses estimates for
  an M4 Max, every later week the time the launches took on your own Mac. So a slower Mac measures fewer models from its
  second week on.

A model that is left out does not stop the ones below it. The results name each one with its reason, for example "too
large for this Mac: 17.7 GB file, 24 GB memory". When a model had numbers the week before and has none now, the setting
`tell` ([docs/cloud-week.md](cloud-week.md)) sends that too. `./bench cloud-week --dry-run` shows your own list. On
23 December 2026 it had 38 models, and the first week came to:

| Memory | Models | Model files | Time, calculated |
|---|---|---|---|
| 8 GB | 25, up to Gemma 4 E2B | 130 GB | M2: 7.5 hours |
| 16 GB | 25, up to 10 GB a file | 200 GB | M4: 8 hours |
| 24 GB | 14, with Gemma 4 26B A4B and Qwen3.8 27B | 199 GB | M4 Pro: 3.5 hours |
| 32 GB or more | 15, with Muse-Glimmer-1.5-30B | 200 GB | M4: 5.5 hours, M4 Pro: 3.5 hours, M4 Max: 2.6 hours |

The times come from launches on an M4 Max, from the size of the file where we have no launch, and from the memory
bandwidth Apple gives for the other chips. They leave out the waiting for a quiet Mac. No Mac with less than 128 GB has
run this list yet. A week that takes longer than one night goes on the next night.

The week runs the published program with the LiteRT-LM release this checkout names (`environment.lock.json`), and with the
llama.cpp and MLX (Swift package) that program holds. A newer one comes with a `git pull`. The old and the new release next to each other
in the same night are not part of this week yet.

Where the list says "not ranked between runtimes", a runtime has no file with the same bits. Its rows show how a model
changes from release to release, and not which runtime is faster.

A file that is larger than the free memory gets one trial launch, which is not counted. If it runs, its rows carry the
note that the file is partly read from disk, because that can make it slower. The disk also needs room for LiteRT-LM's
caches (up to 1.3 times its largest file, removed again). A download leaves a tenth of the disk free, at least 20 GB and
at most 100 GB.

A model with a file of 12 GB or more heats the Mac. This week runs each of its tasks once for each runtime, which shows how
a runtime changes from release to release, but gives no order between the runtimes. For smaller models the same holds for
the speed of reading the real text when two runtimes are less than 10 % apart.

## When it starts, and which runs count

Other programs change the numbers, and at night nobody is there to look. So the run decides by itself and writes down
what it saw.

**Before each launch** it waits until

- other programs used less than half a processor core and less than 2 % of the GPU's time over the last 30 seconds,
- nobody touched the keyboard or the mouse for two minutes,
- the Mac is cool, on its power cable, not in Low Power Mode, and makes no Time Machine backup,
- the memory the model needs is free.

It never stops or slows another program. At `end_by` it starts nothing more, and the next night goes on.

After five minutes of waiting for other programs it says which ones they are, how many cores each keeps busy and since when: in
the log, and once a week to the command of the setting `tell`. **When the load is steady** (it kept within half a core for
those five minutes: a service that does not go away) and takes no more than a quarter of the processor's cores, the run goes on
beside it. Above the quarter it waits. The quarter is a first estimate and no measured limit: in one night's runs on one Mac
with 16 cores, whose records are not published, the runs of a launch nearly always agreed beside about 3 busy cores, and less
often beside 7 to 9. The two groups were other models and tasks, and nothing between was tried.

Beside such a load both lines for the processor count from it, and from the smaller one when a part of it goes. Each of its rows
says how many cores were in use (`rows_with_note`), so do its records (`busyCoresBeforeLaunch`), and the last line of the run
counts these rows. The page and the weekly text say it too, from half a core on for the CPU and from one core on for the GPU:
**there a number from such a week is not called slower or faster than one from a quiet week.** The names of your own programs stand
only in the folder `log` of the results. With `"strict": 1` the run keeps waiting until `end_by`, and says so then. It always waits for a program that uses the GPU.

**After each launch** it reads the totals macOS keeps for every program. During the launch it looks at the GPU every 10
seconds, because macOS forgets a program that has ended. Whether a run counts is decided by what other programs used,
never by the speed it gave. A launch is set aside when

- other programs used more than two processor cores (one in eight on a smaller Mac, at least one),
- other programs used more than 5 % of the GPU's time,
- macOS moved more than 100 MB of memory to the disk,
- the Mac slept, lost its power cable, or went into Low Power Mode.

It is then taken again, at most twice. After that the row has a reason and no number.

A launch on a quiet Mac is repeated once when its runs disagree or the Mac was hot. If the second one is no better, its
number stays and carries a note (`rows_with_note` in `SESSION.json`).

The processor lines come from tests on an M4 Max. With other programs below half a core, as many launches were off by
more than 1 % as with nothing beside them (7 %). Above two cores it was 30 %. A second program that kept the GPU busy took
70 % off the speed of writing the answer. The 5 % line for the GPU and the 100 MB line are not measured. They are
estimates.

A model is measured whole or not at all, because runtimes can only be compared inside one night. If the night ends in the
middle of a model, that model starts again the next night. The models that were finished are not repeated. A model that
finds too little free memory or disk gets two nights. After that the week ends without it and names it.

## Settings

In `cloud-week.json`. What you leave out keeps the value shown here.

```json
"this-mac": {"start": "01:00", "end_by": "07:00", "disk_gb": 200, "hours": 6, "memory_share": 0.6,
             "quiet": {"start_cpu_cores": 0.5, "start_gpu_percent": 2, "start_idle_seconds": 120,
                       "drop_cpu_cores": 0, "drop_gpu_percent": 5, "drop_swapped_mb": 100, "strict": 0}}
```

`"drop_cpu_cores": 0` means one core in eight, at least one. For a list of your own, write
`"lists": {"this-mac": "my.cells"}`.
`python3 scripts/cloud_week/quiet_mac.py` shows what the run would wait for now.

## The results

`<results>/raw/<date>-cloud-week-this-mac-mac/`:

| File | What it holds |
|---|---|
| `*.jsonl` | the records of the runs that count |
| `SESSION.json` | what ran, the versions, and a reason for each row without a number |
| `list.cells` | the rows of this night |
| `quiet_log.json` | how busy the Mac was before and during each launch |
| `*.disturbed`, `*.attempt1`, `*.cut`, `*.trial` | runs that do not count: disturbed, repeated because they disagreed, cut, a trial |
| `runner.log` | everything the programs printed |

These files name neither your programs nor your home folder, so you can pass the folder on. The log of the schedule does
name the programs that kept the Mac busy. The load times and the peak memory of LiteRT-LM are those of a first start,
because its prepared weights are deleted after each launch.

## When it does not work

| You see | Do this |
|---|---|
| "this Mac measures from 01:00 to 07:00 only" | The Mac slept at night. Let it wake (above), or change `start` and `end_by`. |
| "the hours of the settings are over; other programs use …" | A program was busy all night. The log of the schedule names it. |
| no folder, and nothing in the log | `./bench cloud-week --schedule-status`, and look where the checkout lies (above). |
| "programs that have ended and macOS itself" use many cores | A script that starts hundreds of programs a second is in no list. `sudo eslogger exec` names them. |
| "this Mac runs on its battery" | Plug it in. The next night goes on. |
| "the disk has … GB free and … GB are needed" | Free some space, or make `disk_gb` smaller. |
| "… lies on a disk that is not connected" | Connect it; the log has its name. The other models are measured without it, and this one at the next start with its disk. |
| "the results folder lies on a disk that is not connected" | Nothing ran. Connect it, or name another folder (`results` in the settings file); the next start begins the week. The setting `tell` hears of it once a day. |

## As a GitHub Actions runner

In place of the schedule on the Mac, GitHub can start the week. You need a private repository of your own that has the Mac
as a self-hosted runner, with the runner
[installed as a service](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/configure-the-application).
Do not use a public repository: a pull request from a stranger could run its code on your Mac.

1. Give the settings a folder of their own on the Mac. The results go beside them, because GitHub empties the checkout at
   each start:

   ```bash
   mkdir -p ~/edge-llm-bench-week
   cp cloud-week.example.json ~/edge-llm-bench-week/cloud-week.json     # then set "devices": ["this-mac"]
   ```

2. Copy `docs/examples/week-on-your-own-mac.yml` to `.github/workflows/` of that repository. Write the full sha of a commit
   of this repository into it, and a time between `start` and `end_by` of your settings. GitHub counts in UTC, so choose a
   time that fits in summer and in winter.
3. If the Mac has the schedule from above, take it out: `./bench cloud-week --remove-schedule`.

A start by the clock keeps to the hours of your settings, like the schedule on the Mac. A start with the button "Run
workflow" begins at any hour. The log of the job is on GitHub, and it names the programs that kept the Mac busy.
