# Compare these numbers with another set

`./bench check-against` reads another set of speed numbers and compares it with the ones measured here. It says which
numbers agree and which do not. Two numbers are compared only when the conditions listed below are known on both sides and
the same. For every other pair it names the first condition that differs or is not known. Anything else that is not known
stands under the row. It uses no device. It asks the network for one thing: which bytes a model file held (`--offline` leaves that out).
Use it when you have speed numbers of your own, from a sheet or from `llama-bench`, and want to know whether they agree
with the ones here.

```bash
./bench check-against their.csv
```

A short sheet is enough: `Model`, `Repository` and `File` on the Hugging Face Hub, `Phone` and `Decode (tok/s)`. What is the same for all its rows is said once:

```bash
./bench check-against their.csv --their-runtime LiteRT-LM --their-version v0.21.0 --their-accelerator gpu --their-run second \
  --their-context 2048 --their-prompt-tokens 1024 --their-output-tokens 256
```

## The other set

A CSV, TSV or JSON file. A sheet with one row per measurement works as it is:

```
Device,Model,Runtime,Version,Accelerator,File,SHA256,Threads,Prompt tokens,Output tokens,Context size,Run,Clock limit,Decode (tok/s),Prefill (tok/s),TTFT printed (s),Peak RSS (MB)
```

| Needed | Without it |
|---|---|
| Device, model, runtime | The command stops and says what to add |
| Accelerator: CPU, GPU or NPU | The row is not read, unless the runtime's name says it |
| Prompt and output length, or a task name of this repository | The row finds no partner |
| One of: decode, prompt speed, first token, memory | The command stops |

These have to be there too, or the row is shown and not compared:

| Condition | How to give it |
|---|---|
| Version of the runtime | `Version`, with the kind of file where a release has several: `b13368-snapdragon` |
| The model file | `Repository` on the Hugging Face Hub and `File`. The command looks up there which bytes had that name. If the file was changed under its name, `Date` or `Model revision` says which one you had. Or give `SHA256`. An MLX model is a folder: give its commit |
| Threads of a CPU run | `Threads`; `default` when the command names no number |
| First or second run | `Run` |
| Context size | `Context size` |
| A phone's CPU: its clock limit | `Clock limit`: how many percent below its maximum the limit stood when the run started, 0 for a free one |
| A Galaxy phone: which chip | Its model number as the device (`SM-S942Q`), or `Chip`. One name is sold with two chips |
| llama-bench: which repetition the speeds are | `Which repetition counts`, written as `prefill 1 of 5; decode 2 of 5`, `prefill middle of 1 to 3 of 5; decode middle of 2 to 4 of 5` or `mean of 5`, and `Tokens before the reply`. A file that llama-bench wrote itself is read the first way where the device's name says a phone or a tablet, and the second way on any other |
| llama.cpp on a Mac or an iPhone: which runs of one process the speeds are | `Which repetition counts`, written as `runs 2 to 4` or `run 1` |

Other conditions are read when the sheet has them. The report lists the columns it did not read, with their words
under each row. A unit stands behind the column's name, `TTFT (s)` or `ttft_ms`. A speed without one is taken as tok/s. A time or a memory number without a unit stops the command.
Decimal commas are read when the columns are separated by `;` or the number is in quotes. A column
`Settings` holds what else was special, such as `taskset f0`; a row where only one side has a setting is not compared.

A 0 or a negative number is no measurement: the report names it and does not use it. A memory number needs its kind in the
column's name (`RSS`, `Peak RSS`). For repeated runs the report compares the medians.
For the bench's own records, `check-against` compares the middle memory reading during a run.
`./bench page` compares the peak, the highest reading during a run.

LiteRT-LM prints a time to the first token that it computes: the prompt's time and one average reply step. On a phone's GPU
the measured time can be more than four times as long (`methodology/measurement.md`, TTFT). Our table holds both, so a
column that is compared with it says which one it is: `TTFT printed (ms)` or `TTFT measured (ms)`, or `"kind"` in a map. Without
that word both numbers are shown and not compared. This holds for LiteRT-LM on Android, Windows and Linux and for its
1,024 / 256 benchmark, and on Android for ONNX Runtime and ExecuTorch's Gemma 4 runner, whose own clocks start after the
question was handed over; elsewhere there is only a measured time. A `device-runs.csv` of this repository needs no word: one
from before the measured time was read holds the printed number, and ours is then taken by the same.

`Run` says which run of its process a row is: `first` or `second`, `cold` or `warm`. A number is read the same way: 1 is
the first run of a process, 2 and up are later ones. When a 0 stands under the same conditions too (device, model,
runtime, version and so on), 0 is the first run and 1 a later one. In a column called `Cold run`, 1 means yes, and `Run (0 = cold, 1 = warm)` is read as it says. A 0 or a 1
that stays unclear is left out, and the report asks for `first` or `later`. If your numbers count new processes, use `--set run=first`.

Give one row per number, for example the median of your runs. When two rows have the same conditions and date, no number is
taken from them, and the report names both. Of two dates the newer counts. Without a column for the bits, they are read from
the file's or the model's name (`Q4_K_M`, `int8`, `4bit`).

A cell that says something else than such an option wins. A row is left out, with the reason, when its `Runtime` cell names another version, run, context size or number of threads than its column or the option, or holds a word that the program does not know while an option fills one of these ("LiteRT-LM beta"). `./bench check-against --help` lists the options. `--set` also gives one value to every row, and wins over the cells. llama-bench needs it: its files name no device, no hash and no clock limit. These two
commands measure what our llama.cpp rows measure (`native-benchmark-1024x256`):

```bash
llama-bench -m model.gguf -t 4 -p 1024 -n 0 -r 1 -o jsonl > theirs.jsonl
llama-bench -m model.gguf -t 4 -p 0 -n 256 -d 1024 -r 2 -o jsonl >> theirs.jsonl
./bench check-against theirs.jsonl --set device=SM-S942Q --set file_sha256=<sha256> --set clock=<percent>
```

- The tool takes the repetition that our numbers are, the first of a prompt test and the second of a reply test
  (`methodology/fairness-rules.md`, same-pass-rule), not the mean in `avg_ts`. More repetitions do no harm. `-o csv` holds
  only the mean, so its rows are not compared.
- Give each file one model, one length and one thread count, the prompt first. A test that ran after others met a warm
  device and is not compared.
- Leave the other options alone. A row with another value (`-ub 64`, `-fa 0`) or an option that the tool does not know is
  not compared; the report names it. `--no-warmup`, `--prio` and `--delay` do not stand in the file, so nobody sees them.
- The Pixel 11 Pro has no scheduled CPU mask. If you set one, use it for both commands and record it
  with `--set settings="taskset <mask>"`.

If your columns have other names, write a map and pass it with `--map my-map.json`:

```json
{"columns": {"device": "Phone", "model": "Network", "runtime": "Engine", "accelerator": "Unit",
             "prompt_tokens": "In", "output_tokens": "Out",
             "decode": "Gen", "first_token": {"column": "First", "unit": "s"}},
 "fixed": {"version": "0.21.0"}}
```

`scripts/check_against_maps/` has the ready maps; a map without `columns` adds to them. A sheet with one row per model and a block of columns for each runtime
takes a `per_row` list: one entry per runtime, each with its own `columns` and `fixed`.

`--ours` is the side of this repository: by default `results/summary/device-runs.csv`, or a results folder, or the folder
of one run. Give it again for another set.

## Which rows are compared

A row of theirs is put beside a row of ours with the same device model, model, runtime and accelerator, and nearly the same
lengths. When several fit, the one with the nearest conditions is taken, then the newest. The speeds play no part in that
choice. The pair is compared only when all conditions above are the same on both sides:

- The prompt length has to be the same. An output length may differ by up to 2 %, and the row says so.
  llama.cpp's CPU runs do not print how long the reply was. Its length is counted from the stored reply, can be a few
  tokens off (never above the run's limit), and stands there with the word "counted".
- Two clock limits of a phone's CPU go together when both stood at most 5 % down at the start, or within 2 points of each
  other, or when both numbers come from one job on a lab phone. How far the limit falls during a run does not count.
- No program can read the limit of an iPhone. Ours counts as free when the phone started cool, so write 0 for a cool one.
- An MLX cache grows with the text, so a context size that only one side gives is named and keeps nothing apart.
- When one side does not say which unit of a phone it used, the row says so and is compared. So it is with the threads and the
  clock limit of a GPU run.

Our number is the median of all launches that count. If yours leave out the first launch, say so in a column `Launches`
(`without the first`), and ours are taken the same way.

Which of our runs count is decided in `scripts/render_leaderboard.py`. In a folder that
`./bench cloud-week` wrote, CPU runs count even when the phone held its clock low, and the report says how low.
`--include-cpu-capped` does the same for any other folder or file.

In the README's small clone the report prints the command that gets a record it needs.

## What our records say

Each record of a Mac, iPhone or Windows run names its conditions: `conditions.run` (which run of its process it is),
`conditions.threads` for a CPU run (`engine default` where the program sets no number), `model.sha256`, and the context size.
The runners add what the program does not write. Where records lack one, `scripts/session_check.py` says in a note which cell
they belong to, how many they are and what they lack; their numbers still count. `provenance.runnerForm` 2 marks the records of runners that do this. The hash of a file in numbered shards, and of an MLX folder, is one hash of all their files
(`content_key` in `scripts/model_bits.py`). A Core AI bundle is named by the `main.hash` it carries; the
record of one without it says so (`provenance.modelShaSource` `none`) and is taken.

Older records lack some of these, and are not refused. The report takes them from what the record and the files of its
own session prove, and leaves the stored files as they are:

| Condition | Taken from |
|---|---|
| Threads of llama.cpp in the app | The program's rule, two cores less than the device has and at most 8, and the number of cores in the record |
| Threads of LiteRT-LM in the app | The program sets none: the engine's default |
| The model file | The commit that the record names: `models/files-of-old-records.json` holds the hash the Hub gives for it. Else the notes of the session |

A condition that nothing proves stays unknown, and the row says so.

## The result

The first line puts each row of theirs into one group: beside ours, waiting only for columns of their sheet, in need of their
file or build, not measured here yet. Other groups are named when they occur.
When no row can be compared, one more sentence counts the speeds that lie near theirs. It is no proof of agreement.

The report ends with the answer to "Do the two sides agree?": how many compared rows do, by the rule of `agree` and `close` for each of their numbers. The other rows are listed first.

| Word | Meaning |
|---|---|
| `agree` | Ours lies within 5 % of theirs. `--tolerance 10` changes that, `--tolerance first_token=10` for one number |
| `close` | It does not, but theirs lies between the lowest and the highest of our own repeated runs. If those lie more than 15 % apart, the word is not used |
| `differ` | Neither |
| `not compared` | A condition differs or is not known, and the first such condition is named. The numbers say nothing about agreement |

Both examples below show the output from the day this guide was written. The numbers can change as the command changes.

The first compares LiteRT-LM on one Galaxy S26 on two nights.

```bash
./bench check-against results/raw/2026-12-20-dashboard-v1-s26-t-android --ours results/raw/2026-12-23-dashboard-v1-s26-t-android \
  --where runtime=litert-lm-cpu --where model_id=litert-community/Qwen3.5-0.8B --where task=long-context-1024-gen256
```

```
2 rows of theirs: 2 beside ours, 0 complete on our side and waiting only for columns of their sheet, 0 need their file or build, 0 not measured by us yet.
…
Compared 2 of their 2 rows, 8 numbers: 1 differs, 0 differ and are known, 0 close, 7 agree (within 5 %).

DIFFER

  SM-S942Q | litert-community/Qwen3.5-0.8B | litert-lm cpu | long-context-1024-gen256 | second or later in a process
    decode            37.0 theirs      43.4 ours tok/s   +17.4 %  differ
      their 3 runs lie 29 % apart
    prompt speed     577.5 theirs     579.2 ours tok/s    +0.3 %  agree
    first token      2,395 theirs     2,370 ours ms       -1.0 %  agree
    memory           1,362 theirs     1,364 ours MB       +0.2 % (median)  agree
    first condition that differs: none, all known ones are the same
    theirs: 3 runs, 2026-12-19, 2026-12-20-dashboard-v1-s26-t-android; the clock limit fell in 3 of 3 runs, by up to 44 %
    ours: 3 runs, 2026-12-22, 2026-12-23-dashboard-v1-s26-t-android; the clock limit fell in 3 of 3 runs, by up to 39 %
```

Read the condition with care:

- It is the first in a fixed order that starts with chip, version and file. It proves no
  cause: for that, measure again with only that condition changed.
- "Not known" lists what a side does not give. Look there when nothing differs.

`--csv FILE` writes one line per number, with the record of ours. `--html FILE` writes one table for another page.

## Both numbers side by side

`--table` shows a number beside another only in the rows that are compared. Every other row stands below the table with one
open question and no number:

```bash
./bench check-against results/raw/2026-12-20-dashboard-v1-s26-t-android --ours results/raw/2026-12-23-dashboard-v1-s26-t-android \
  --where 'model_id=*Qwen3.5-0.8B*' --where task=short-chat --table
```

```
THE SAME CONDITIONS
…
  SM-S942Q | litert-community/Qwen3.5-0.8B | litert-lm gpu | short-chat | first of a process
                            theirs      ours
    decode, tok/s             83.3      85.3
    prompt speed, tok/s      255.9     252.8
    first token, ms          385.0     394.8
    memory, MB               446.0     481.0
    both: version v0.21.0, file litert-community_Qwen3.5-0.8B_Qwen3.5-0.8B_mixed48_h1024.litertlm, bits …, context size the file's default
    first token: their 3 runs lie 25 % apart
    theirs: 2026-12-19
    ours: 2026-12-22, 3 runs
    our record: results/raw/…

CANNOT BE COMPARED
  SM-S942Q | bartowski/Qwen_Qwen3.5-0.8B-GGUF | llama.cpp cpu | short-chat | first of a process
    Same version? b12986 theirs, b13368 ours. 1 more condition is not the same or not known.
```

With `--table`, `--html` writes this form. `--csv` and the exit code are those of the full report.

## Differences you already know

A difference that somebody has looked at goes into a file. It stays in the report and no
longer fails the job. Here is a made-up example.

```json
[{"device": "Example phone", "model": "Qwen3 0.6B", "runtime": "LiteRT-LM", "accelerator": "CPU",
  "task": "long-context-1024-gen256", "run": "second", "number": "decode", "diff_pct": 17.4,
  "reason": "their phone was charging, ours was not", "date": "2026-12-23"}]
```

```bash
./bench check-against their.csv --known known.json
./bench check-against their.csv --write-known new.json   # adds the new ones in this form; give each a reason
```

`number` is `decode`, `prefill`, `first_token` or `memory`. An entry without a reason or a date is not used. When the
difference moves by more than the tolerance (or the entry's `"within"`), it counts as new. When it is gone, the report says
so. An entry with threads, file, context or bits covers only those.

## In a weekly job

| Exit code | Meaning |
|---|---|
| 0 | At least one number agrees or is close, and nothing differs beyond the list of known differences |
| 1 | Something differs that is not in the list |
| 2 | A file could not be read. With `--need-all`: a row of theirs was not compared |
| 3 | Nothing to compare: no row has the same conditions on both sides. Also when every compared number is in the list |

```bash
./bench check-against their.csv --ours <results folder> --known known.json --csv check.csv --html check.html
```
