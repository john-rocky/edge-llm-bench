# One table from every record

This folder turns the speed records of the bench into one page. A row is one model on one processor,
with one task and one condition. The runtimes stand side by side in it. You need Git and Python 3.9 or newer, about 1.5 GB of disk space, and nothing else: no model, no phone, no `setup`. On Windows, use PowerShell and type `python` for `python3`, in printed commands too.

```sh
git clone --depth 1 -c core.longpaths=true https://github.com/john-rocky/edge-llm-bench
cd edge-llm-bench
python3 next/make.py --records results/raw --out mine/page
```

Then open `mine/page/index.html` in a browser. Run all commands of this guide in the top folder of the clone.

If you have a clone already and the command says that `results/raw is not a directory`, the clone was made without the raw records. `git sparse-checkout disable` downloads them (about 1 GB on disk). On Windows, run `git config core.longpaths true` before it, because some of the records have long names. To put your runs beside the published numbers, give both folders in one command.

```sh
python3 next/make.py --records results/raw --records mine/results --out mine/page
```

At a terminal the command reports
each stage and prints the page path when it finishes. All public records take about ten minutes to read. Where Node is
installed, the page is then drawn and checked in every state, which can take another hour. For a first look, give one folder of `results/raw`.

Keep the folders outside one another and separate from `--out`.
The order in which you type them changes no number. The records of this checkout’s `results/raw`
keep their paths, and every other path starts with the folder as typed, so `./mine/results/` adds
`mine/results/`. If you give only parts of `results/raw`, the part whose name comes first keeps its paths. Without any of them it is the folder whose name comes first
(uppercase letters sort before lowercase ones). A home such as `/home/you` or `/Users/you` is written as `~`. If two folders
produce the same name for a folder, file, set or launch, the command lists both folders and stops.

Copies count once. The original is the record of `results/raw`, or else the one in the folder whose
name comes first. Only the records of `results/raw` get web links.
The output includes `folders.json` with the arguments in order.


To measure a model of your own and see it in the table, read [ADDING.md](ADDING.md).

## How to read the table

- **A row holds one condition.** A 4-bit file, an 8-bit file, a run with a draft model and the first reply
  after a start each have a row of their own. A file that mixes widths belongs to the smallest width that
  holds at least a tenth of its weights. Widths up to 4 bits count as 4, those from 5 to 8 as 8. **Details** shows the mix.
- **Newest** shows the newest release of each runtime that was measured on the line; where a newer one is left out, **Details** says why.
  **Fastest decode** shows, for each runtime, the set of runs with the highest Decode speed, among its complete sets whose answers passed the
  check and the set that Newest shows. A set with a warning takes part only where nothing better placed does. **Same day** shows the newest day
  on which at least two runtimes ran on one device.
- **Total time** starts when the program asks the runtime for a reply and ends when the call returns. If no clock says when it returned, we add
  the engine’s own times for that pass up to the last token. Where our program stopped its clock and the engine wrote on, no whole time is shown,
  and the table says why.
- **The page shows numbers and the conditions of each one.** It does not say which runtime is better. **Colour the fastest** is off when the page opens, unless the link has it on. It marks
  in green, in the Decode columns alone, the highest number of a row and those within 5% of it before rounding. It looks at the numbers only: they can be from different
  days, files or releases, and their answers may not have been checked yet. A number with a broken reply, a failed answer check or too few runs or passes, or an
  estimate, is never green; if it is the highest, its row has no green. A row that shows only one Decode speed has no green either.
- **A few words beside a number** say what to know about it, such as a day that differs, too few runs or an estimate. The number stays, for
  every runtime alike.
- **Details** in a row opens the release, the file, the day, the settings, the command and the record of its numbers, as far as they were
  recorded. It also says what does not stand beside a number: answers that nobody checked, another program that ran at the same time.

## When there is a new release

```sh
python3 next/week.py --model qwen3-0.6b --runtime llama.cpp litert-lm --processor cpu --task short-chat
python3 next/week.py --model qwen3-0.6b --runtime llama.cpp litert-lm --processor cpu --task short-chat --clock "Fri 05:30"
```

The first command downloads the programs and model files that it needs and measures the newest available release of each engine. On the first run
there is nothing to compare. Run it again to check for a newer release. When it finds one, it measures
old and new in turns in one set and says what got faster or slower.
When the last complete measurement was started 28 days ago or more, it measures the newest release alone, whether it is new or not. Each run builds `mine/page` again from `mine/results` alone. To keep a page with other records there, add `--page mine/weekly`.

The second command prints a cron line, a launchd file and a PowerShell line (Windows starts it only while you are signed in).
Use the one for your computer to check every Friday at 05:30.

| Exit | What it means |
|---|---|
| 0 | Nothing was measured, no new change was found, or the machine was busy. |
| 1 | Something failed, is waiting or was given up. |
| 2 | Check the command or the lists. |
| 10 | A measurement finished and found a new change. The screen names it. |

## When something is wrong

| `make.py` ends with | What it means |
|---|---|
| 0 | The page is built. |
| 1 | There is no new page. The reason is on the screen. An older page in `--out` stays as it was. |
| 2 | An option, a folder or a line of the lists cannot be used. The screen names it. Nothing was replaced. |
| 4 | The page is built, but a check found a difference, for example a second program that works out every cell by itself and got another answer. The screen names it. Do not publish this page. |

The page builder skips unreadable records. It reports a wrong field in a record and goes on, or ends with 1 where the page needs that field. If a list line contains invalid
JSON, the build stops because the entry cannot be identified. The page lists omissions and reasons at the bottom where it knows the machine. `inputs.json` lists each record’s results or explains its exclusion. Without Node the drawn page is not checked, and the screen says so. `--every-check` ends with 2 in that case.

`--out` belongs to this command alone. It refuses a folder that holds anything else.

## What comes out

`index.html` is the page in one file. It asks no server for anything. `view.json` holds the same numbers for other
programs, `inputs.json` the way of every record, and `watch.json` what became faster or slower from one release to the next.
`pairs.json` is empty while the option `orders` is false; with `orders` true it holds every comparison with its result or the reason why it has none.

## What is in this folder

| | |
|---|---|
| `lists/` | What the program knows: models, files, runtimes, machines, conditions, words and widths. Your own lines go to `mine/lists`. See [lists/README.md](lists/README.md). |
| `read/` | The only place that knows what a record means. |
| `choose.py` | Which number stands where. With `orders` in `lists/options.jsonl` also which two are compared and which one is green. It names no model, runtime or machine. |
| `check/` | Works out every cell a second time and never reads `choose.py`. |
| `for_page.py`, `page/` | Draw the page from `view.json`. |
| `add.py`, `run.py` | Add a model, a file, a runtime, a condition or a machine, and measure it. |
| `plan/` | The list that is written before a measurement, so that a half-finished one is seen. |
| `releases.py`, `week.py`, `watch.py` | Find new releases, measure them on a schedule, and tell when a release became slower or faster. |
| `agree.py`, `export.py` | Lay somebody else's numbers beside the table, and write records for another program. |

## Changing it

Run the tests before and after, each by itself from the top folder, for example `python3 -B next/test_add.py`.
A new model, runtime, condition or machine is a line in a list, never a change of a program.
