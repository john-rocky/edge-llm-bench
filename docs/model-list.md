# The model list

This page is for people who keep the list. To see the models that your computer can compare, run
`./bench compare --list`.

`models/tracked-models.json` is the one list of the models this bench follows: why each is there, its file for
each runtime, how many bits each weight group of that file is stored at, whether the file answers, and which device
cannot hold it. Tables that measure these models are generated from it. No speed is stored in it.

```bash
python3 scripts/model_list.py check                                   # also in CI
python3 scripts/model_list.py counts
python3 scripts/model_list.py gaps                                    # GGUF and MLX files to make
python3 scripts/model_list.py gaps --runtime litert-lm                # LiteRT-LM files to make
python3 scripts/model_list.py add ORG/NAME --why pipeline             # find files, read bits, read the licence
python3 scripts/model_list.py intake                                  # a proposal from the Hub; writes nothing
python3 scripts/model_list.py licence ORG/NAME --note "what the text allows"
python3 scripts/model_list.py answer results/answer-check/DATE/*.json   # take the records' verdicts
python3 scripts/model_list.py write                                   # regenerate the tables and the catalog
python3 scripts/model_bits.py --compare FILE_A FILE_B                 # two files, group by group
```

Run them in a checkout that has `results/`. Without it, as after a sparse clone that leaves `results/` out, `check`
reports answers that are missing and `add` rewrites the generated lists without them.

## Why a separate set of same-bits rows

The rows of `matrices/dashboard-text-v1.cells` run each runtime's published file as it is. Their recipes differ, and
each row says so. Such a row shows what a user of that file gets. It does not show how two runtimes compare, because
one may read fewer bytes per token than the other.

A same-bits set answers the second question. In a set, every runtime's file stores each weight group of the text
decoder at the width the other runtimes store that group at:

| Set | Body | Output head | Token embedding | Seen as |
|---|---|---|---|---|
| `w4` | 4 | 4 | 4 | INT4 everywhere; `Q4_0` or `Q4_K` in every tensor; MLX 4-bit |
| `w8` | 8 | 8 | 8 | INT8 everywhere; `Q8_0`; MLX 8-bit |
| `w4e8` | 4 | 4 | 8 | INT4 with an INT8 embedding table |
| `w4h8` | 4 | 8 | 8 | INT4 with an INT8 embedding and head, or one INT8 table tied to both |

The body is every weight of the decoder outside those tables (matrices of 65,536 elements or more; smaller ones and
vectors are not counted). A per-layer embedding table, where there is one, must
be stored at the embedding's width. A group counts as stored at one width when at least 98% of its weights are.

Every file of a set must also hold the same number of weights in its body and its tables, 1% apart at most. A file
without a table, with a shard missing or read wrongly stays out that way. A file whose form the reader does not know is
listed under `unread` with the reason; its bits are never guessed. A next-token drafter stored beside the decoder is
not counted.

Average bits per weight with scales and zero points still differ a little inside a set (INT8 per channel is about 8.01, `Q8_0` is 8.5), so
`models/file-bits.json` keeps that number too.

Bits are read from the file's own headers. A name is not enough: several `Q4_0` GGUF files on the Hub keep the
embedding at 6 bits and some layers at 5, and an MLX "4bit" folder can hold modules at 8.

## Fields of one model

| Field | Meaning |
|---|---|
| `id`, `name`, `base`, `released`, `params_b`, `added` | the model's own Hub repo, the date that repo was created, the date it entered this list |
| `shown` | the name for a reader, "LFM3-VL-2B (text only)", written by `write` for a model whose name says that it reads pictures, pages or sound (VL, VLM, V, Vision, OCR, Omni, Audio): the bench asks it text alone. `check` refuses the list without it. `name` stays as it is: tables and pages find the model by it |
| `base_revision` | the commit SHA (40 hex digits) the Hub reported for `base` when `add` last read it. Older entries may lack it until the next read |
| `mac_row_minutes` | optional planning estimate for one four-run Mac payload row, including launch and teardown but excluding the inter-row cooldown. A positive whole number of minutes, rounded up from the slowest row of that model on the M4 Max (first taken from the runs of 2026-12-21). |
| `why` | `core`, `weekly-v1`, `aa-phone` and `aa-desktop` (on the Artificial Analysis phone or desktop page), `named` (picked one by one), `pipeline` (a conversion that passed its checks) |
| `licence` | the Hub tag, the licence and policy files and their hashes (a changed or added one ends an approval), and either `read` (the date its text was read; a standard Apache-2.0 or MIT text is recognized, any other text waits for a person) or `declared` (the Hub tag says Apache-2.0 or MIT and the repo ships no file: enough to measure files others published, not to make or host one). When the publisher's card or README says Apache-2.0 or MIT in a sentence of its own, not only in the tag, a person quotes that sentence and the revision with `licence --note`, which sets `read`: a made file may then be made and hosted, its card quoting the same sentence beside the standard text |
| `files` | per file: runtime, repo, file, revision, content hash (for an MLX folder it covers the config, the tokenizer and the template too), size, the set it belongs to, and `answers`; an MLX folder also has the `model_type` of its config, and a week leaves out a type that the pinned MLX has no code for (`models/mlx-swift-types.json`) |
| `files[].answers` | per backend: pass (all four right), cut (the token limit ended a reply, a long thought for example, and the other answers are right) or fail, how many are right (`right`), whether a table may run the file (`usable`), the device, the date and the record of `scripts/answer_check.py` (four short questions, whole answers kept) |
| `sets` | per set and runtime: the files in it, or `missing` with the reason and the nearest files |
| `unread`, `litert_repos` | files that could not be read, each with the error; repos that hold this model under another name |
| `same_weights` | other packages of the model on the Hub, each with how a person saw that its weights are the same (`add --same-weights ORG/NAME "HOW"`). A LiteRT-LM repo whose card names such a package belongs to this model |
| `mlx_repos` | MLX repos of accounts the search does not read for MLX, each read by a person (`add --mlx-repo`); the name must still be the model's |
| `skip` | devices that do not run this model, each with its reason |
| `not_made` | why the bench makes no file of its own for this model where no listed file matches (optional); the table prints it beside the missing set |
| `follow` | LiteRT-LM files (`ref` = ORG/REPO/FILE.litertlm) and the platforms (`on`) whose weekly table runs them on the GPU every round, whatever their bits and whether or not the model is in the weekly round, so a rebuilt file is measured again on each engine version; on the Mac and the iPhone the id is the ref without `.litertlm`, entered in `models/extra-catalog.json`. These are LiteRT-LM rows alone, not same-bits rows. `bytes`: the file's size, for a file that is not among the model's `files` |
| `thinking` | the `enable_thinking` value passed to llama.cpp's template; null passes nothing |
| `weekly_ids` | model ids the weekly tables use that are not in a tracked file's repo |
| `weekly_round` | which table the rows go to: true, the weekly one, which the schedule runs; false, `matrices/dashboard-tracked-onchange-v1-<platform>.cells`, which no schedule runs: a person starts it when a model enters the list or a runtime's version changes (the command is in its first lines). `add` leaves a new model there, `./bench track NAME` puts it into the weekly round |
| `native_rows` | `["android"]`: the weekly Android table also runs this model's complete sets on `native-benchmark-1024x256` (each runtime's own benchmark, 1,024 tokens in and 256 out, forced), in the weekly round or not, and also for a set whose other rows are in `rows_in`. LiteRT-LM runs it warm (`regime=warm`: the record is the second iteration of one process), on the CPU and the GPU; llama.cpp by `llama-bench` on the CPU. The Mac and iPhone tables have this task for every model |
| `beside` | newer files of the weekly run that are measured beside the older ones (written by `newer`, `add` and `intake`): `old`, the older file's whole entry with its commit, `new`, the ref of the newer one, `since`, and `night`, the day of the newest comparison on an attached phone. See [A newer file of a model](#a-newer-file-of-a-model) |
| `replaced` | `{older ref: newer ref}`, for an older file that is still on the Hub under its own name: it stands behind the others of its set |
| `first_run` | LiteRT-LM files made for a Mac's GPU that have no speed from a Mac yet (written by `newest_files.py`): `ref`, `since`, `new` for one that came to the Hub that day, `renewed` for one whose content changed under its name, `rows`, the day its rows came, and `late`, the day it gave up its place without a speed. The Mac's weekly table has rows for three such files at once, new ones first, once they passed the answer check |
| `retired` | the date and the reason a model left the rounds; it gets no rows, and its entry and results stay |
| `cloud_sets` | the set of this model that only the cloud phones' week runs: the project's own phones have no time left for its rows in their week |
| `rows_in` | the hand-written table that already holds this model's same-bits rows; none are generated |
| `rows_in_sets` | the sets that table covers (optional; all of them when absent). The other sets get generated rows |
| `by_processor` | what `./bench track` found out when the model came in and a runtime had more than one file for a set (`set`, `runtime`), for the CPU or the GPU (`on`): the file whose rows run there (`ref`) and the reason (`why`). On a GPU it is LiteRT-LM's file with `gpu` in its name beside the plain one, also when it has other bits; `bits` says so then, the lists repeat it above the rows, and the other runtimes set their file of those bits against it where they have one. On a CPU it is the faster one by the times of the answer check, with the `speeds` of all of them in tokens a second and the `machine`; a difference counts from 20 % on, and only when a second round, the other way round, shows it too. These speeds only tell two files apart, and no page shows them |
| `choose` | files a person named for one platform (`on`) and one `set`, each with its reason (`why`), printed in the table; at most one per runtime. The rows of LiteRT-LM on a CPU keep the usual order, and so does every row whose named file has not passed the answer check. `export` does not read this field |

## When a row is written

A set's rows go into `matrices/dashboard-tracked-v1-<platform>.cells` (`weekly_round` true) or
`matrices/dashboard-tracked-onchange-v1-<platform>.cells` (false) when all of these hold:

1. every runtime has a file at the same bits;
2. every runtime has a file whose answers can be used, on every backend it was asked on: each of the four questions got an answer that ends, is not empty and does not loop, and at least two are right. A file made for a GPU by its name may fail on a CPU: then only its answers on a GPU count. The list says how many are right (`right`); a file with all four right is taken first (an Android table runs two of the three runtimes, and waits for all three);
3. the licence was read, or is a declared Apache-2.0 or MIT;
4. the device holds the largest file the table runs (`devices` gives each limit and where it comes from). An Android
   row excludes a device that does not; a Mac or iPhone table, whose rows take no such exclusion, has no row then.

Otherwise the table carries one comment line with the reason: for a complete set that waits, and for a model with no
complete set. `counts` and the `sets` field say it for every set. Above its rows each set names the first 12 digits of
the revision and of the content hash of its files. The runners fetch by repo and file name and do not compare that hash yet. The one session anchor of
each table is a drift reference with no claim about bits, and needs none of the four. The Mac yardstick and the iPhone app take the new ids
from `models/extra-catalog.json` (`BENCH_EXTRA_CATALOG`), so a new model needs no new app build unless its
architecture does.

**The Mac's run of this table comes in short pieces.** One run of all of `matrices/dashboard-tracked-v1-mac.cells`
takes many hours. So `write` also writes `matrices/rungs/m4max-k-<model>.cells`, one file for each model: first a small
reference measurement, the same in every file, that shows how fast the Mac is at that time, then the model's rows in the
table's order. Each file is meant to run in about 30 minutes, so that it fits between other work and a run that breaks
off costs little. A model that needs longer gets the files `-1`, `-2` and so on. The times are estimates, from the
slowest row measured so far (`mac_row_minutes`), else from the model's size; a model with no measured time and 10 billion
parameters or more, or of unknown size, gets one file for each row. In `ops/dashboard-v1/schedule.json` these files are
part `k` of the Mac's week.

The Android table is also written in parts, `matrices/dashboard-tracked-v1-android-<n>.cells`, for the phones that
cannot hold all of its files at once. `devices.<phone>.part_gb` is the room one part may take on that phone, in GB: its
free space with the copies of the other weekly runs gone, less the free-space floor of `schedule.json`. A part is filled
in table order until the next set would take a phone over its `part_gb`; each file counts once, and a file LiteRT-LM
runs on the CPU once more, for the weight cache it writes beside it. A set is never cut: its rows are compared with each
other and run in one session. Each part starts with the session anchor. The schedule names the parts, all of them, as
extra files of a phone in place of the whole table; `write` and `check` say when a phone has only some, or one that is gone.

## The weekly run

`./bench cloud-week` measures one job per model on each kind of device. Its lists are read from this one by one function,
`week()` in `scripts/model_list.py`; no other place picks a model or a file for it.

| Device | Generated by `write` |
|---|---|
| cloud Android phones | `matrices/ddp-weekly-v1.cells`, `matrices/ddp-weekly-v1.files.json` |
| cloud iPhones | `matrices/ddp-iphone-weekly-v1.cells`, `matrices/ddp-iphone-weekly-v1.files.json` |
| a Mac | `matrices/mac-weekly-v1.cells` (`scripts/cloud_week/mac_list.py write`) |

A model has a job when its licence is read and a LiteRT-LM file at the bits of one of the sets has usable answers. Until
then the list ends with its name and the reason; a file that nobody has asked yet is not one that failed. The job takes the set with the most runtimes, and of those the one with the fewest bits. A runtime
without a file at the same bits has an excluded row with the reason, and the job's rows are then followed from release to
release but not ranked between runtimes.

**Order.** A model without `week` stands behind the models that have it, the newest first, and a limit of money or time drops
from the end. `week` of a model is one of:

- a number: its place;
- `{"skip": "why"}`: it is not in the weekly run;
- `{"order": 1, "all_tasks": true}`: on the cloud Android phones it runs the real text and the short prompt too, and not only
  the 1,024 and 256 tokens of every model. Two models have it. It stays with the model when the order changes;
- `{"order": 3, "set": {"mac": "w8"}}`: a set chosen by hand for a platform;
- `{"order": 6, "only": ["android"]}`: the place, and all that stands beside it, holds for these kinds of device; for the others
  the model has no `week`;
- `"first": 2` beside `only` with `android` alone: a week takes the model as if its place were 2, before the one that has it, and
  leaves it out that late. Its rows stay at the place of `order`, and the head of the list names the models taken first. Versions of the program from
  before 25 December 2026 do not read that line: they take the first five models of the file, and those stay the same;
- `{"order": 3, "files": {"android": [REF, REF]}, "note": "how their bits differ"}`: files that are no set, never ranked;
- `{"order": 4, "also": {"android": [FILE]}}`: an ExecuTorch file that only the cloud phones run, and only with `"executorch": true` in the
  settings of `./bench cloud-week`: one row on the CPU beside the job's others, in the list behind the word `#executorch:`. It must have the bits of its set and answers that passed. A job whose set has other bits leaves it out. `week` names it in
  full: repository, revision, sha256 and size of the file and of its tokenizer, the recipe, and the page that says how it was made.
- `{"order": 1, "own": {"files": [REF, REF], "note": "with …"}}`: its job, and a second one with each runtime's own published
  file, whatever its bits; LiteRT-LM may have two, one for the CPU and one with `gpu` in its name. The second jobs stand at the
  end of the list. They add no model and run only on the first Android phone. The ordinary default week leaves both out.
  [What it costs](cloud-week.md#what-it-costs) says when they run and how to ask for both.
- `"pair": [REF, REF]` beside `own`: two LiteRT-LM files of the model, the older one first, and the newer one is the file of `own`
  for the GPU. In the second job both start in turns. When the newer file has proved itself, take the pair out.

A model whose `why` is `pipeline` alone needs a `week` to be in. The list says so only where that is all it lacks.

To put your own model in: `./bench track NAME --place 3` ([Adding a model](#adding-a-model)). The models from that place on
move back by one. An ordinary cloud week takes the first six on the Galaxy S26 and four each on the Pixel 9 and iPhone 16 Pro. A new LiteRT-LM release takes three on the Pixel 9. A model without a
place is followed on the phones and the Mac, and waits in the cloud list. The command names the model that a new place moves
out.

### A newer file of a model

`python3 scripts/model_list.py newer` asks the Hub about every file the Android phones run (the cloud phones' week, the generated
tables of the attached ones and the files a model follows) and writes what it finds into the next list. `--dry-run` prints the changes and the rows, and writes nothing. A newer file is

- the same name with other content (another sha256; a commit that leaves the file as it is changes nothing), or
- a new name in the same repository whose bits put it in the same set. A name that differs in a word for another kind of file
  (`gpu`, `gptq`, `mtp`, `ekv4096` and the like) is not taken for a newer one, and neither is any new name for a model whose
  files `week` names by hand.

| State | What the list of the cloud Android phones has |
|---|---|
| the newer file has no usable answer yet, or failed | the older file alone, at its own commit |
| it passed the answer check | both, in turns, in the model's one job: each `native-benchmark-1024x256` row of the newer file is followed by the same row of the older one. The comment above the rows gives both names, commits and sizes. Other tasks run the newer file alone |
| one job has three counted runs of both files on every processor it measured | the newer file alone. `newer` prints both speeds of both files and the difference |
| the same, and on a phone's newest such job a speed of the newer file is more than 5 % lower, each of its runs below each run of the older file | both, every week, until a later job shows no such loss or a person takes the newer file: `newer --take ORG/REPO/FILE` |
| a phone has no room for both | the newer file alone, with the reason above its rows |

Two files of one name need two names on a phone: the older one's row says `file=NAME_at-COMMIT.litertlm`, and
`matrices/ddp-weekly-v1.files.json` holds its commit, size, sha256 and its `name` on the Hub.
Room is `week.room_gb`: the GB one job may take, each file once and a file LiteRT-LM runs on the CPU once more for its weight
cache. A job never has more than 26 rows.

`newer` reads the runs from `results/raw`. Where `./bench cloud-week` keeps its results in another folder, name it, or the
two files never part: `newer --raw cloud-week-results/raw`. While a pair is not finished, `newer` says which processor lacks
which runs in the last job.

The attached phones' tables (`dashboard-tracked-*-android*`) get the same pair: the older file's row stands right after the newer
one's, in the forced task, or in the first task of a file without a forced row, and each row of either file names its commit
(`revision=`). The parts of the table are cut as if the older file were not there, and a phone whose part then has no room for it
(`devices.<phone>.part_gb`) is left out of its rows (`exclude-on`). Their weekly
table has one such pair at a time, for a week of nights has no hours for more: the pair that no night has compared goes first. Three
counted runs of both files in one night are the comparison there. Where both kinds of phone run a pair, the older file leaves after a comparison
on each, or on one of them from two weeks after the answer check. A file that a model follows is followed to its new name.
Tables written by hand keep the names they have.

`./bench track NAME` looks for new LiteRT-LM files of a listed model too. On a Linux x86-64 computer, where it can ask a file, it reads the model anew when there is one; every other start names the file and changes no row.

So after a new file: `newer`, the answer check of the file, `answer` with its record, the next weekly run, and `newer` again.
[One command](#every-day-without-a-person) does all of it.
The tables of the Mac and the iPhone change to a file of the same name as soon as it passes the answer check, and to a file with a new
name when the older one leaves.

### Every day, without a person

`python3 scripts/newest_files.py` is `newer` with the answer check, made for a daily job. It compares sha256, never names.

| What happened | What it does | Its line |
|---|---|---|
| a file is new | starts the file's answer check, here or in a queue | `found: ...` |
| the check passed | writes the rows of both files | `passed: ...` |
| the check failed | leaves the older file alone in the rows | `did not pass: ...`, with the record a person looks at |
| a file made for a GPU did not pass on a CPU | no row; its record and its entry say that this judges nothing | `not judged: ...`, with the command for a computer with the GPU |
| a queued check gave no record for 3 days | | `no answer: ...` |
| a file for a Mac's GPU has rows for two weeks and no speed | gives its place to the next file | `no speed: ...` |
| Hugging Face did not answer | nothing; the next start asks again | says so, and ends with 1 |

A file made for a GPU by its name (`_gpu_composite_v0200` or `_v0200` of the pinned LiteRT-LM, or `gpu` without a version) counts too, new or in the list for
long, when no Mac table runs it and it has no speed from a Mac. It gets rows in the Mac's week alone (`first_run`) and leaves them with
its first speed. One start asks three such files at most, new and small ones first. When such a file gets new content under its old name, the Mac's
rows wait until the new content passed the answer check, and only a run after that day counts as its speed.
A file that a model follows on the Mac (`follow`) is told and asked too, but its rows do not wait: they run what Hugging Face has under the name.
No CPU row and no phone takes it: a name does not say that a phone loads the file. Where the phones run
an older file of the same kind as the model's own (`own` in `week`), its line says so, and a person gives the new one that place. The check asks on a CPU; when that
fails, the line gives the command for a computer with the GPU.

A file of another program (GGUF, MLX) that no phone runs keeps its entry when its content changes, until `add` reads it anew: without an
answer check of the new content its set would lose its rows. One start makes about 900 requests, and Hugging Face takes 500 in five
minutes from one address: a start takes about ten minutes, and says so while it waits.

**What no list takes.** Each start also keeps the public files of the listed models that stand in no list, in
`newest-files-left-out.json`: `ref`, `sha256`, `day` (its last commit), `runtime`, `base` and `reason` (made for one chip, another
quantization, too large, ONNX, a repository without the model's name ...). The first reading is one line, later files get one line a
repository: `left out: ...`. It reads the accounts named in `scripts/left_out.py`, no other account, and says what it did not get to. A
program reads the result with `newest_files.left_out()`, which asks no Hub.

The lines are printed and added to `newest-files-news.txt`, each once: `newest-files.json` holds what earlier starts did. The
command commits nothing. `git status` shows what a person or a job has to commit: the lists and, in `results/answer-check`, the records.
It ends with 0 when all steps worked, also when a file did not pass.

Without a setting the check runs where the command runs: it downloads the file, asks four questions and deletes it. A check that has not
ended after 40 minutes is stopped, the command says so and ends with 1: a large file needs another computer (below), or a start by hand. It needs
`litert-lm-api` from PyPI (or `llama-server`, for a GGUF) in the version of `environment.lock.json`, and says so before the download when it
is not there. To run it on another machine, put two commands into `ops/local-paths.json` (this machine's own file):

```json
{
  "answer_queue": "ssh bench-box 'cd edge-llm-bench && git pull -q && nohup {command} > {name}.log 2>&1 &'",
  "answer_collect": "rsync -a bench-box:edge-llm-bench/results/answer-check/ {folder}/"
}
```

`{command}` is the check, to run in a clone of this repository there; a queue of your own can also use `{name}`, `{memory_gb}` and `{disk_gb}`.
The first command must end by itself: the answer is fetched by the second one at a later start.

## Adding a model
One command takes a model from its name to its rows in every weekly list:

    ./bench track LFM3-1.7B

The name can also be `ORG/NAME`, a link, or a converted repo, which stands for the model its card names. The
first lines say whether it is measured: how many runs are stored, the newest day and the devices, and which rows the lists
that run have, or why there is none. For a file (`./bench track ORG/REPO/FILE --dry-run`, or a link to it) they speak of this
very file first, then of its model. With `--dry-run` nothing is written. A name that fits several models is not guessed: the
command lists them. Or write the name on a line of `models/wanted.txt` and run
`./bench track`: it takes in every line that is not followed yet. The command

1. finds the model's files on the Hub and reads their bits and the licence (`add`, below);
2. asks one file of each runtime the four questions of the answer check. This runs on Linux on x86-64 only, installs the
   pinned engines by itself, and fetches the files one at a time (it prints their size first) and deletes them afterwards.
   Under a wrong answer stand the question, what was expected and what came, and after the last file whether the other
   runtimes' files got it wrong too, and whether the lists may run the file.
   On another computer the model is listed, and the last lines say what to run where. Where a repository has a file for GPUs beside
   the plain one, the GPU rows run that one. Where a runtime has several files at the same bits, each is asked, and the faster one
   runs on the CPU (`by_processor` in the list);
3. writes every file that is made from the list: the tables, the phones' parts with their hours in `schedule.json`, the cloud
   lists, the app's catalog;
4. says for each phone and each weekly run how many rows the model has, in which night they come, or why it has none.

It ends with exit code 0 when nothing waits. What can wait for a person: a licence that is no standard text (the line names
the command to run after reading it), a model without a LiteRT-LM file in the list, and a phone whose week is now longer than
seven nights (the line names the lists that no longer fit). The nights are counted by hours alone; a phone short of room
leaves lists out as well. `python3 scripts/dashboard_job_selftest.py` plays the weeks with the room each phone had and
prints what never ran: run it after adding a model of more than about 2 GB. Then commit what it wrote, and run
`./bench track NAME --fetch` once on the computer the phones hang on: at night the job downloads nothing.
`--dry-run` shows all of this and writes nothing.

A cloud week and a Mac's week measure the list of the checkout they start in, so in a clone or a fork of your own nothing
more is needed. Models that are added here reach your weeks when you update your clone. A [workflow](cloud-week.md) measures
the list at the commit it names: write the name of your own repository and the full sha of one of its commits there.

The first line makes these weeks read the newest list from this repository's main instead. They then leave out a model that
only your list has. The second line takes that back:

    ./bench track --own-list off
    ./bench track --own-list on

`off` writes `"new_models": true` into `cloud-week.json` (`--settings FILE` for another file), so run it after you have made
that file: a copy of the example made later takes the setting away again.

    ./bench track --list                    # the models of the week with their places, those that left it, the versions
    ./bench track LFM3-1.7B --stop "why"    # out of every weekly run

A stopped model gets `retired` with the date and the reason. Its rows leave every list made from this one, the models behind
it move up by one place, and its entry and its results stay. Lists written by hand are not changed: the command names those
that run and still measure the model, and ends with exit code 1 until a person has taken its lines out. A stopped model stays
out, also when its name stands in `models/wanted.txt`, until `./bench track NAME --again`.

To ask one file by hand, on a Mac too, install its runtime's Python package or program at the pinned version
(`android/engine-pins.json`), and run the line of that runtime. The first word of the last line is the verdict:

    pip install litert-lm-api==0.21.0 huggingface_hub
    hf download litert-community/Qwen3-0.6B Qwen3-0.6B.litertlm --local-dir m
    python3 scripts/answer_check.py litert-lm m/Qwen3-0.6B.litertlm \
        --ref litert-community/Qwen3-0.6B/Qwen3-0.6B.litertlm --out results/answer-check/$(date +%F)

    hf download ggml-org/Qwen3-0.6B-GGUF Qwen3-0.6B-Q8_0.gguf --local-dir m
    python3 scripts/answer_check.py llama.cpp m/Qwen3-0.6B-Q8_0.gguf --llama-server PATH/llama-server \
        --ref ggml-org/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q8_0.gguf --out results/answer-check/$(date +%F)

    pip install mlx-lm==0.32.2        # on Linux also: "mlx[cpu]"
    hf download mlx-community/Qwen3-0.6B-8bit --local-dir m/mlx
    python3 scripts/answer_check.py mlx-swift m/mlx --ref mlx-community/Qwen3-0.6B-8bit --out results/answer-check/$(date +%F)

`--ref` is the file's name in the list. Then `python3 scripts/model_list.py answer results/answer-check/<date>/<record>.json`
takes the record in and writes every list; it refuses a record whose content is not the listed one.

`intake` proposes and writes nothing: it reads the Hub as below on a copy of the list and prints (or writes with
`--out`) which models it would add, change or remove; a person adds a model with `add`. It keeps nothing of its own
between runs. Each run, every
published `.litertlm` file of litert-community and mlboydaisuke is either left out by a rule read anew (last committed
before 2026-12-01, a base in `intake_skip`, a base checkpoint, a retired model, a card that is not a text model's) or
belongs to the base its card names. The models are those a person added plus those bases. A model of the list stays while
a card names it, also a card that is not a text model's; such a card alone brings no new model in. Each is read from the Hub
again, and a repo whose card names another base is not taken by name. A run ends with exit code 0 only when every
published file that is not left out is in the list by name or content or cannot be read for a lasting reason, every
model a person added was reached by its own reading, no listed LiteRT-LM file was replaced on the Hub during the run,
and the list passes its checks; otherwise it ends with exit code 1, and its proposal is not to be taken as it stands
(the next run starts again from the Hub).

A licence is read without a person only when it is the standard Apache-2.0 or MIT text, no other licence or policy file
stands beside it, and its copyright line names a holder a person has read before (`KNOWN_HOLDERS`). A person's reading
covers the licence and policy files by their hashes; terms written only on a model card are not watched. An answer
belongs to a file's content under any name: a record whose answers cannot be used keeps every file of that content out of the rows.
A file's answers are not kept by hand: they are what the records in `results/answer-check` say for its content.

`add` searches litert-community and mlboydaisuke, the model's publisher, ggml-org, unsloth, bartowski, lmstudio-community and
mlx-community. It accepts a repo only when its name is the model's name plus a format or bit suffix, so a fine-tune is
not taken for the model. Of litert-community and mlboydaisuke it takes the `.litertlm` files, but none whose name says that it is for
one chip or the browser or that it is a drafter. A file that also reads pictures (`vl` in its name) is taken where its repo has no other.
In a GGUF repo it reads a file named as the model, an optional bits word (`-INT4`, `-8bit`),
then `Q4_0`, `Q8_0` or `Q4_K`. Running it again refreshes the files; an answer stays with a file only while its content hash
is the same.

## Making a same-bits file

`gaps` lists the GGUF and MLX files this bench would make: for a model of interest (a `why` other than `pipeline`
alone; `named` is a model picked one by one) whose licence text was read and that `make_skip` does not
name, each set where a LiteRT-LM file is listed and llama.cpp or MLX has none. `make_skip` maps a base repo to the reason,
as text, why no file of it is made. A w4e8 set of a model whose GGUF or MLX file was read with a tied head is left out:
the tied table stores the embedding's width, so such a file would be a w4h8 one. That sign comes from files others
converted, not from the source's config; a model with no such file is tried, and the made file is read like any other.

`gaps --runtime litert-lm` uses the same model and licence rules. It lists a set once when it has no LiteRT-LM file
and a llama.cpp or MLX file whose content has no answer check that makes it unusable. As in `pick`, it reads the verdicts the list
holds and the newest record of each ref, content, runtime and backend: a check run again after a fix replaces the
earlier verdict once `answer` has taken its record into the list, and a content whose answers cannot be used under any ref or on any
backend is left out. `against` gives the ref chosen by `pick`, trying
llama.cpp first, then MLX, with `against_checked` true; when the list records no pass yet, the first llama.cpp file, else the
first MLX file, with `against_checked` false (a check may have passed on disk and not yet been taken in with `answer`; the LiteRT-LM file can be made meanwhile). A same-bits
row is written only when a file of every runtime of the set has usable answers. Both commands leave out retired models and give
`base_revision`, the base repository's commit as the Hub reported it when `add` last read the repository's
information, or null if the list has no revision yet; it does not establish which snapshot an existing conversion used.

A made file enters the list like any other, through `add` and the answer check.

The long-input lists (`matrices/dashboard-longinput-v1-*.cells`, once a month: `docs/dashboard-recurring-job-v1.md`, "Lists
that run once a month") are generated with these tables, for the two models and sets named in `scripts/long_inputs.py`,
from the same files. When a table changes to another LiteRT-LM file, its rows here are excluded until that file's context
length is in `models/context-lengths.json`; `python3 scripts/litertlm_context.py <repo/file>` reads it without a full download, and
`newest_files.py` adds the length of a newer file by itself.
