# The weekly comparison on your Mac

Your Mac measures LiteRT-LM, llama.cpp and MLX (Swift package) on the same models, each with its own file, once a week, at
night. Nothing is built: the benchmark program and the model files are downloaded and checked.

Each result can include a short code called `unit`. It tells your Mac apart from others of the same model.
The results never store your Mac’s serial number.

## Switch it on and off

You need a Mac with Apple silicon and macOS 27 or newer, and a clone of this repository. The [README](../README.md) begins
with the lines for it, from `git clone` to `./bench setup`. Type every command of this page in the folder of the clone.

After setup on a new Mac, check `./bench forms --plan` and run `./bench forms` once while the Mac is quiet.
Use `./bench forms --show` to see which files and settings were fastest here. The weekly schedule stays the same.

Write a file `cloud-week.json` there. For your Mac alone, this is all of it:

```json
{"devices": ["this-mac"]}
```

```bash
./bench cloud-week                              # one week now, at any hour
./bench cloud-week --install-schedule           # every week, at night
./bench cloud-week --remove-schedule            # no more
```

With only `"this-mac"` in `devices`, the week needs no cloud project and costs nothing.

**A week by hand** begins at any hour and lasts as long as a night has, six hours if you change nothing. When it was
stopped or its hours are over, the same command goes on with the models that are left. When the week is complete, the
next one may begin six and a half days after its start. In between, the command can take a first look at a [new release](#a-new-release).

**Every week, at night:** `--install-schedule` prints the one file it writes, the time it starts, and the command that
shows the last run. It asks nothing and needs no administrator. If a system of your own already starts your Macs, you do
not need this schedule: take the published programs (`releases/index.json`) and the list
(`matrices/mac-weekly-v1.cells`), and start them your way.

The Mac must be on, plugged in and logged in at that time. A Mac that sleeps at night can wake itself:
`sudo pmset repeat wakeorpoweron MTWRFSU 00:55:00`. A Mac holds one repeating wake-up, so this replaces one of your own
(`pmset -g sched` shows it). On its battery a Mac is neither kept awake nor measured. Do not keep the checkout in Desktop,
Documents or Downloads: macOS keeps programs that start by themselves out of these folders.

**Over ssh.** The schedule needs somebody logged in at the Mac's own screen. Where nobody is, `--install-schedule` ends
with "macOS did not take the launch agent" and puts nothing in. Start each week by hand there, inside `screen`, which
comes with macOS: `screen -S week` opens a window, and there you type `./bench cloud-week`. Without `screen` (or `nohup`)
a run ends when its connection closes. Press Control-A, then D, before you leave, and come back with `screen -r week`.

`--remove-schedule` takes out the nightly start and nothing else. It prints what is left, each with its command: the
wake-up (`sudo pmset repeat cancel`, which also cancels one of your own), the model files of the default list with their size, the
benchmark programs, the work folder and the log.

Downloading model files can take most of the first night. These commands show what is due and download the files for the next measurement by day. If a first look is due, they use its plan.

```bash
./bench cloud-week --dry-run
./bench cloud-week --fetch
```

To stop a run that is going on: `kill $(cat ~/.cache/edge-llm-bench/week/running)`. The engine ends too, and the models
or pairs that were finished keep their results. `./bench cloud-week` goes on with the others.

To compare the runtimes on one model now, without a week: `./bench compare Qwen/Qwen3-0.6B --set w4 --fetch`, then the same line
without `--fetch` ([docs/compare.md](compare.md)). Each `--set` has model files of its own, so `--set w8` needs its own `--fetch`
first.

## What your Mac measures

The list is `matrices/mac-weekly-v1.cells`. It holds one job for each model, and it grows when a
model is added to this repository ([docs/model-list.md](model-list.md)). A job has three tasks:

1. exactly 1,024 tokens in and 256 out, in each runtime's own benchmark mode,
2. a real text of that length,
3. a short question, about 20 tokens in and up to 128 out.

Each is one warm-up run and three counted runs, and the runtimes take turns.

Your Mac starts at the top and leaves out what does not fit:

- **Memory.** A runtime may hold at most three quarters of the Mac's memory, by what it held in our records. Without a
  record, its file may take up to 60 % of the memory (`memory_share`).
- **Disk.** The model files of a week take at most 200 GB (`disk_gb`) and stay for the next week. With `"keep_files": false`
  the disk needs room for the largest model, the anchor's file, their caches and the space that the run keeps free.
- **Time.** The plan takes at most 6 hours (`hours`). Downloads and waits come out of the same night. The first week uses estimates for
  an M4 Max, every later week the time the launches took on your own Mac. So a slower Mac measures fewer models from its
  second week on. The first model of a night always starts. A later one starts only when it fits into what is left,
  because one that `end_by` cuts off is measured again from its first row. A shorter one takes its place, and the next night
  begins with the long one.

A model that is left out does not stop the ones below it. The results name each one with its reason, for example "too
large for this Mac: 17.7 GB file, 24 GB memory". While a run goes on over several nights, a higher `disk_gb` or `hours`
brings back a model that was left out for it. When a model had numbers the week before and has none now, the setting
`tell` ([docs/cloud-week.md](cloud-week.md)) sends that too. `./bench cloud-week --dry-run` shows your own list. On
23 December 2026 it had 38 models, and the first week came to:

| Memory | Models | Model files | Time, calculated |
|---|---|---|---|
| 8 GB | 25, up to Gemma 4 E2B | 130 GB | M2: 7.5 hours |
| 16 GB | 25, up to 10 GB a file | 200 GB | M4: 8 hours |
| 24 GB | 14, with Gemma 4 26B A4B and Qwen3.8 27B | 199 GB | M4 Pro: 3.5 hours |
| 32 GB or more | 15, with Muse-Glimmer-1.5-30B | 200 GB | M4: 5.5 hours, M4 Pro: 3.5 hours, M4 Max: 2.6 hours |

**MLX's Python package is optional.** With it, Qwen3 0.6B, 1.7B and 4B also do tasks 2 and 3 in that package. It loads other
files than the Swift package does, so a difference between the two can come from the file. Without it, the bench's list leaves
these rows out and the week is still complete. It needs Python 3.14, for example from
[python.org](https://www.python.org/downloads/):

```bash
python3.14 -m venv ~/venvs/mlx0325
~/venvs/mlx0325/bin/pip install --only-binary=:all: -r tools/python-envs/mlx0325.requirements.txt
```

If one of these lines fails, delete the folder `~/venvs/mlx0325`. While it is there, the week tries it and counts these rows as missing.
The folder is named after the version of MLX. When this page names another one after a `git pull`, type both lines again.

The times come from launches on an M4 Max, from the size of the file where we have no launch, and from the memory
bandwidth Apple gives for the other chips. They leave out the waiting for a quiet Mac. No Mac with less than 128 GB has
run this list yet. A week that takes longer than one night goes on the next night.

The [model list](model-list.md#the-weekly-run) follows each runtime's fastest measured public file, and changes it for one that is
5 % shorter. The page's front row goes by [the same rule](../methodology/fairness-rules.md#3-quantization-is-explicit--).
The files can have different bits. The page shows those bits beside the model, and an order holds for these files.
Two runtimes can be ranked even when the third is missing. Only files with different bits need the same weekly
set of runs. Files of equal bits can be ranked across weeks.
The list names the missing runtime. With only one runtime, the page follows it from release to release.

A file that is larger than the free memory gets one trial launch, which is not counted. If it runs, its rows carry the
note that the file is partly read from disk, because that can make it slower. The disk also needs room for LiteRT-LM's
caches (up to 1.3 times its largest file, removed again). A download leaves a tenth of the disk free, at least 20 GB and
at most 100 GB. The plan adds up the downloads, as the files stay on the disk. It marks
the models that would not fit and gives the free space needed for the whole plan.

A model with a file of 12 GB or more heats the Mac. This week runs each of its tasks once for each runtime, which shows how
a runtime changes from release to release. It puts two runtimes in order only when one is far ahead: for the speed of
reading the 1,024-token text on the Mac's GPU, by more than 10 % if either of the two has only one launch.

## A new release

Your Mac checks the public release index and verifies each download against its SHA-256.
At first the pinned program is the one your checkout names. A separate look at MLX would need a build by hand.

**The first night between weeks.** When a Mac program with a newer LiteRT-LM or llama.cpp comes out,
your Mac tries the newest release of each, one at a time: first a look whose second night is still due, then LiteRT-LM. It starts with the pinned
program and runs the two in turns. It takes as many whole pairs as fit in `hours`, first the native
benchmarks, then long contexts, then short chats. It waits for quiet before every launch. If another
program disturbs one launch, the whole pair starts over.

The text for `tell` and the file `look.tsv` say what changed. A second night checks just what moved or
gave no number, at least 12 hours later and on another UTC day. The week comes first, so no automatic
look starts in the last 36 hours before it. A look costs nothing and needs no cloud account.
After two failures of the same kind during download, it waits for a new release. To try again by hand,
use `./bench cloud-week --release litert-lm=v0.22.0` with the release you want. It works while `first_look` and `new_releases`
are on, as they are by default.

**In the week.** On the first night your Mac chooses the newest published program for a newer LiteRT-LM.
Even if the Mac already took a look, it runs both programs on each LiteRT-LM task of the first six models
that fit. The extra launches and rests count toward the hours of the week. If a pair would put the model
over the limit, the Mac leaves out the pair first. The page and the weekly text show what changed.
Once the week has measured a pair, there is no further look at that release. If a look was underway,
`tell` gets one line saying why it ended.

**After two weeks.** The second week repeats the comparisons to check what changed. Once the comparisons are over, the new
program runs all three runtimes on the whole list and becomes the pin for the next look. If the programs
measure differently, the Mac stops trying that pair after two nights. Other failures can take four nights.
A newer release takes its place next week even if a comparison is still open. If the Mac cannot get
the new program or it fails before giving a number, the week uses the program of your checkout and says why.

Set `"first_look": false` to turn off looks between weeks and keep the weekly comparisons.
Set `"new_releases": false` to turn both off and keep running the program of your checkout.

## When it starts, and which runs count

Other programs change the numbers, and at night nobody is there to look. So the run decides by itself and writes down
what it saw.

**Before a launch** the Mac checks for quiet. In the week it checks a pair as a whole. Between weeks
it checks each launch in the pair separately. It waits until

- other programs used at most half a processor core and at most 2 % of the GPU's time over the last 30 seconds,
- nobody touched the keyboard or the mouse for two minutes,
- the Mac is cool, on its power cable, not in Low Power Mode, and makes no Time Machine backup,
- the memory the model needs is free.

It never stops or slows another program. At `end_by` it starts nothing more, and the next night goes on.
In the week a pair starts only if the estimate leaves time for both programs and their rests.

After five minutes of waiting for other programs it says which ones they are, how many cores each keeps busy and since when: in
the log, and once per run to the command of the setting `tell`. **When the load is steady** (it kept within half a core for
those five minutes: a service that does not go away) and takes no more than a quarter of the processor's cores, the run goes on
beside it. Above the quarter it waits. The quarter is a first estimate and no measured limit: in one night's runs on one Mac
with 16 cores, whose records are not published, the runs of a launch nearly always agreed beside about 3 busy cores, and less
often beside 7 to 9. The two groups were other models and tasks, and nothing between was tried.

Beside such a load both lines for the processor count from it, and from the smaller one when a part of it goes. Each of its rows
says how many cores were in use (`rows_with_note`), so do its records (`busyCoresBeforeLaunch`), and the last line of the run
counts these rows. The page and the weekly text say it too, from half a core on for the CPU and from one core on for the GPU:
**there a number from such a week is not called slower or faster than one from a quiet week.** The names of your own programs stand
only in the folder `log` of the results. With `"strict": 1` the run keeps waiting until its time is over, and says so then. It always waits for a program that uses more of the GPU than that.

Within a row or pair the Mac runner repeats a launch once if other programs used at least six cores in half or more of the readable passes or at least 10% of GPU time in any pass or launch.
It waits up to three minutes for quiet, then saves the launch in `.jsonl.busy` and gives the row its usual rest. A launch keeps its number and gets a mark
when the Mac does not get quiet, when the repeat is busy too, or when the waits and repeats of the run have taken five minutes.

**After the launch or weekly pair** it reads the totals macOS keeps for every program. It also checks the GPU every 10
seconds, because macOS forgets a program that has ended. Whether a run counts is decided by what other programs used,
never by the speed it gave. A launch is set aside when

- other programs used more than one processor core in eight (at least one core), beside a steady load that the run had accepted,
- other programs used more than 5 % of the GPU's time,
- macOS moved more than 100 MB of memory to the disk,
- the Mac slept, lost its power cable, or went into Low Power Mode.

If a record shows that other programs used at least 1 % of GPU time, its GPU row gets no order.

A launch set aside is taken again, at most twice. After that the row has a reason and no number.

In the week a launch on a quiet Mac is repeated once when its runs disagree or the Mac was hot. If the second one is no better, its
number stays and carries a note (`rows_with_note` in `SESSION.json`).

If a weekly launch fails to write a usable record, the Mac tries it once more after the last model if time and
the files allow. This includes the anchor. A first look between weeks already repeats the whole pair.
When some rows still have no number, the week reports what failed. If the pinned LiteRT-LM cannot open a
file, the report names the version and the file. Other models can still run.

The processor lines come from tests on an M4 Max. With other programs below half a core, as many launches were off by
more than 1 % as with nothing beside them (7 %). Above two cores it was 30 %. A second program that kept the GPU busy took
70 % off the speed of writing the answer. The 5 % line for the GPU and the 100 MB line are not measured. They are
estimates.

The week measures a whole model in one night so the runtimes can be compared. If the night ends in the
middle of a model, that model starts again the next night. The models that were finished are not repeated. A model that
finds too little free memory or disk gets two nights. After that the week ends without it and names it.
If a hard stop damages a state file, the next start sets it aside and names it in the log.

## Settings

In `cloud-week.json`. What you leave out keeps the value shown here.

```json
"new_releases": true,
"new_models": false,
"this-mac": {"beside_models": 6, "start": "01:00", "end_by": "07:00", "disk_gb": 200, "hours": 6, "memory_share": 0.6,
             "keep_files": true,
             "quiet": {"start_cpu_cores": 0.5, "start_gpu_percent": 2, "start_idle_seconds": 120,
                       "drop_cpu_cores": 0, "drop_gpu_percent": 5, "drop_swapped_mb": 100, "strict": 0}}
```

- `beside_models` sets how many models at the top of the list get both programs. Zero starts the new program alone.
- `"keep_files": false` deletes the files of a model as soon as it is measured, and the next week downloads them again.
  Files that the week did not download itself stay, and so does the small model that every night starts with. `--fetch`
  does not work with it.
- `new_releases` lets the Mac follow published programs without updating the checkout.
- `new_models` takes the latest weekly list and its file tables from the same commit. It is off by default.
  If either cannot be read, the Mac uses both from your checkout. A list of your own stays as it is.

`"drop_cpu_cores": 0` means one core in eight, at least one.
`python3 scripts/cloud_week/quiet_mac.py` shows what the run would wait for now.

### A list of your own

Name it in `cloud-week.json`. The file lies beside it:

```json
{"devices": ["this-mac"], "lists": {"this-mac": "my.cells"}}
```

This `my.cells` compares three files of one model on a real text:

```
mac mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat anchor=1 runs=3
mac litert-lm litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32 long-context-1024-gen256 runs=4 context-tokens=2048
mac llama.cpp ggml-org/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_0 long-context-1024-gen256 runs=4 context-tokens=2048
mac mlx-swift Qwen/Qwen3-0.6B-MLX-4bit long-context-1024-gen256 runs=4 context-tokens=2048
```

The first row, with `anchor=1`, is the same small model in every weekly session, so that you can see whether the Mac was as fast as
usual. Each other row gives `mac`, the runtime, the file, the task and its options. `runs=4` is one warm-up run and three
counted runs, `context-tokens` is the room for text and answer, and `cooldown=60` before a launch waits 60 seconds instead of 30.

- The simplest way is to copy rows from `matrices/mac-weekly-v1.cells`: the first one, and those under the headings of your
  models. A row names a file as that list does.
- Only files of this repository's model list can be measured ([docs/model-list.md](model-list.md) says how one gets in). A
  row with another file is left out: "this checkout does not know the file".
- Rows with `mlx-lm` need [MLX's Python package](#what-your-mac-measures). Without it, do not copy them: in your own list they
  count as missing.
- Rows copied with `turns=` run one after the other. The plan and the summary count these rows.
- Write each row once. A second one that is the same stops the week before it begins: "duplicate cell".

`./bench cloud-week --dry-run` shows what your list would run. A list of your own follows the same schedule.
To measure it at once, name another folder in the setting `results`.

## The results

`<results>` is the folder `cloud-week-results` beside `cloud-week.json`, or the one that the setting `results` names. Each night
has a folder `<results>/raw/<date>-cloud-<name>-this-mac-mac/`, where `<name>` is `week` unless your settings give the run a `name`.
A second folder of the same day has `-r2` before `-mac`. A look adds `-look` at the end.

| File | What it holds |
|---|---|
| `*.jsonl` | the record of each launch, warm-up passes too. The record of a launch that was disturbed or cut has `.disturbed` or `.cut` after its name and does not count. A launch that wrote none has its reason in `SESSION.json` |
| `SESSION.json` | what ran, the versions, and a reason for each row without a number |
| `list.cells` | the rows of this night |
| `quiet_log.json` | how busy the Mac was before and during each launch or weekly pair |
| `*.attempt1` | the first runs of a row that was made again, because they disagreed or began warm; they count together with the repeated ones |
| `*.disturbed`, `*.cut`, `*.trial` | runs that do not count: disturbed, cut, a trial |
| `runner.log` | everything the programs printed |

These files name neither your programs nor your home folder, so you can pass the folder on. The log of the schedule does
name the programs that kept the Mac busy. The load times and the peak memory of LiteRT-LM are those of a first start,
because its prepared weights are deleted after each launch.

### Into the records of a checkout

To keep a finished folder with the numbers of this repository, copy it to the computer that has the checkout, on `main`:

```bash
python3 scripts/mac_week_import.py <folder> --check
python3 scripts/mac_week_import.py <folder>
```

The first line reads everything and writes nothing. The second puts the folder into `results/raw`, under the name of the
Mac's chip, and runs the [usual post](dashboard-autopilot-v1.md): it checks the replies, then makes the tables. Give several
folders in one call and the post runs once. A folder that the post holds back, by name, holds back the others of the call too:
call again without it. After any other stop the same call goes on from there. Once a folder is committed, the call changes
nothing.

Keep the checkout on the Mac that measures up to date. The post stops at a night whose releases were not the ones that `main`
had pinned at that time. A newer release that ran beside the pinned one does not stop it.

A Mac that has no name in `DEVICE_DISPLAY` (`scripts/bench_common.py`) is refused. Add its model identifier there, with a
name that says its chip, such as `"Mac16,9": "Mac Studio (M4 Max)"`.

## When the Mac does not start at all

If the Mac stays asleep, only another computer can warn you. Add `"alive": "sh alive.sh"` to `cloud-week.json`.
Every nightly start calls it once, even between weeks. A start by hand stays quiet.
Choose **one** command below. For the first, ask a service to warn you after two days of silence
and save its address in `~/.edge-llm-bench-url`.
For the second, follow [these steps](examples/alive-github.sh) to put [a daily check](examples/still-alive.yml)
in your private GitHub repository and turn on email for failed runs.

```bash
cp docs/examples/alive-url.sh alive.sh
cp docs/examples/alive-github.sh alive.sh
```

## When it does not work

| You see | Do this |
|---|---|
| "this Mac measures from 01:00 to 07:00 only" | The Mac slept at night. Let it wake (above), or change `start` and `end_by`. |
| "the hours of the settings are over; other programs use …" | A program was busy all night. The log of the schedule names it. |
| a warning that the Mac went silent | Check that it woke and you were logged in. Run `./bench cloud-week --schedule-status` and look for `setting alive failed` in the log. |
| no folder, and nothing in the log | `./bench cloud-week --schedule-status`, and look where the checkout lies (above). |
| "programs that have ended and macOS itself" use many cores | A script that starts hundreds of programs a second is in no list. `sudo eslogger exec` names them. |
| "this Mac runs on its battery" | Plug it in. The next night goes on. |
| "… rows ran and gave no number" | `SESSION.json` in the folder of that night names each of them with its reason. |
| "the disk has … GB free and … GB are needed" | Free some space, make `disk_gb` smaller, or set `keep_files` to `false`. |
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
   time that fits in summer and in winter. Commit and push the workflow to your private repository.
   For your first commit on this Mac, [set your Git name and email](cloud-week.md#every-week) first (step 15).
3. If the Mac has the schedule from above, take it out: `./bench cloud-week --remove-schedule`.

A start by the clock keeps to the hours of your settings, like the schedule on the Mac. A start with the button "Run
workflow" begins at any hour. The log of the job is on GitHub, and it names the programs that kept the Mac busy.
