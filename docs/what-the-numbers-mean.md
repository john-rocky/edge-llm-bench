# What the numbers mean

To read the tables, generate `LEADERBOARD.md` with `python3 scripts/render_leaderboard.py` and `DASHBOARD.md`
with `./bench dashboard` (neither file is in the repository).
The HTML page and printed lines from `./bench page` start with the devices and processors in
[list order](../methodology/first-screen.tsv).
The remaining tables follow by device (listed devices in order, then others by name ignoring case) and processor
(CPU, GPU, NPU), with devices measured in the last run first in each group.

## One row per model on the results page

Each device, processor and task has one row per model. The first screen counts each listed model once
at each place, even when it has no runs yet. Each runtime shows one file across all sizes.
Where another eligible public file would change which runtimes are green for a speed, that speed of the row has no green,
and the ※ at the model's name leads to the files and their numbers.
The prompt speed, reply speed, first token, memory and [right answers](right-answers.md) come from the front file.
Open the model's entry to see the file names and bits, and the context length where a model was measured with more than one. Open **Other files of these models** under
the table to see the other rows with their colours.

Only public files that pass the text check can take the front place.
An earlier file can lead too. When its repository has put another content under the same name,
the number keeps its place with a mark until the new content has a number of its own there.
For each file take its line from the last run, or its newest line if it missed that run.
If only builds between releases have numbers, keep the former cell.
Add the time to read the prompt, the time to write the reply and the wait for the first token.
Use the same lengths for all files of a runtime. Leave out a time if any of them lacks it.
The smallest sum wins among files that meet the rule for right answers. On a Mac with a week of its own, the week's file
stays in front until another one is 5 % shorter and its answers have passed ([the rule](../methodology/fairness-rules.md#3-quantization-is-explicit--)).
On a machine that this bench measures regularly, only a number of the newest release leads. A faster file that ran only with an
older release waits under **Other files of these models** for a run with the newest one, and the model's entry says so
(on a Mac only from 5 % on, for a smaller lead changes no file there).
A release that is tried beside the one in use leads only where the runtime has no other number, or where the last night with it ran no older release of that
runtime on the machine, as in a folder of your own.
On any other machine it leads if its sum is at least 5 % smaller than the best sum of the newest release. Its number then has a ※,
its version and its day, and no order.
If none can lead, the previous number and its note stay in the table. On a Mac with a week of its own that holds for files with checked answers.
Without such a number the place is empty, and says why.

Once the files are chosen, the numbers of a row come from the newest set of runs that has all of them in the same versions. One
runtime can differ from itself from day to day, so two numbers of two days can show a gap that no run in turns shows.
A set counts only where the rules allow an order between its numbers. Withdrawn sets, those that a later measurement replaced and those of more than eight weeks before
the newest run stay out.
Where no set has them all, the row starts from the newest set with LiteRT-LM and the fastest other runtime (without LiteRT-LM, the
two fastest), or else from the set with the most of them. The fastest is the one with the highest reply speed.
A set with these two also goes before the one with all where it is newer and quiet, and other programs ran beside the one with all
([from how many cores on](../devices/other-programs.tsv)). An older quiet set never replaces a newer busy one.
A load that is not on record does not make a set busy. Every other runtime takes its number from the newest set beside one of these.
A pair without a set in common keeps its numbers. A row with numbers of different days says so, with every runtime that it shows, in the rows of
other files too.
A number that leaves the row stays in the model's entry with its day and the reason why its set is not used. `python3 scripts/row_sets.py` counts these cases,
and `--pairs` lists the files that need a run in turns.

[Files described as tests](../models/public-files.tsv) appear only under **Other files of these models**.
They have no order or colour.

## Each number

| Number | What it is | Unit | Better | Detail |
|---|---|---|---|---|
| Prompt speed (prefill) | Prompt tokens read per second, as the engine reports it or as the test program times it (llama.cpp on a Mac and an iPhone, for one). LiteRT-LM stops this clock one step before the first token of the reply, the others at that token, so its figure is too high beside theirs. Before a tool here calls one runtime faster than another, it adds that step. In its own benchmark LiteRT-LM repeats one token as the prompt. A mixture of experts reads that faster than a text, so its prompt speed and first token of such a model stand in grey there. | tok/s | higher | [measurement](../methodology/measurement.md#prefill-toks) |
| Reply speed (decode) | Tokens of the reply written per second after the prompt, from the same source. | tok/s | higher | [measurement](../methodology/measurement.md#decode-toks) |
| Time to first token | The wait for the first token of the reply, without loading the model. On Android, on Windows and in its own benchmark LiteRT-LM's is the prompt's time plus the first step, which is timed or estimated. On Android and Windows llama.cpp has none in the fixed-length test and in older runs. | ms | lower | [measurement](../methodology/measurement.md#ttft-time-to-first-token) |
| Memory | Mac and iPhone: `phys_footprint`, what the system charges the process while it answers (a few programs on a Mac, ExecuTorch among them: resident memory, loading included). Android: resident memory; the median leaves the loading out, the peak has it in. Windows: the peak working set. Linux: not measured. LEADERBOARD.md shows the median during a run, DASHBOARD.md the median and the peak, the page of `./bench page` the peak. | MB (2^20 bytes) | lower, but only for one runtime on one device, and not where a note says that the number is compared with nothing | [memory](../methodology/memory.md#peak-memory) |
| Memory of two runtimes | The number above cannot compare them. On a Mac and an iPhone it leaves out weights that a runtime maps from a file (llama.cpp, LiteRT-LM) and holds weights that it allocates (MLX). On a Mac, for LiteRT-LM, llama.cpp, MLX and Core AI, compare `mem_total_median_mb` or `mem_total_peak_mb` in `results/summary/device-runs.csv` (runs since 2026-11-25). LiteRT-LM's GPU rows from 2026-12-19, 15:00 UTC, to 2026-12-23 can read up to 73 % too high there: each launch built the GPU weight cache again. An iPhone has no such total. On Android the number leaves out a part of the GPU's memory, including most of it on a Galaxy S26 (Adreno). | MB (2^20 bytes) | lower | [memory](../methodology/memory.md#three-places-and-a-total-apple-2026-11-14), [Android](../methodology/android.md#gpu-memory-and-vmrss) |
| Bits | How finely the model file stores each weight, for the body of the model, its output layer and its token table. Fewer bits make a smaller file and can make its answers less exact. | bits per weight | – | [model list](model-list.md) |
| Text check | The text check looks for empty or broken replies, repetition and missing topic words. A run whose reply is empty or broken does not count, nor one whose prompt never reached the model. A reply that repeats itself or leaves the subject keeps its number, with the reason beside it and in no order. If the replies of all runtimes have the same fault, the order stands. If only the beginning of a reply was saved and it misses the subject, the run does not count. The check does not say that a reply is correct. Some runs are not checked and still count: an engine's own benchmark, which writes no text, many short chats on Android, and llama.cpp on an Android CPU. | pass, marked or fail | pass | [rules](../methodology/fairness-rules.md#12-a-number-whose-reply-fails-the-text-check-carries-the-reason-and-is-in-no-comparison--) |
| Spread | Highest minus lowest reply speed of the counted runs, divided by their median. DASHBOARD.md and LEADERBOARD.md show the two ends for reply speed, prompt speed and time to the first token, for example “runs 21.4 to 53.0”. Reply speed and first-token time also carry ⚠. The gap must exceed the width in `methodology/widths.tsv` for that device kind, processor, task and number, measured against the lower end. For the first token it must also exceed 10 ms. | % | lower | [rules](../methodology/fairness-rules.md#8-no-cherry-picking--) |

## Which runs count

- A number is the median of the counted runs of one device, engine, processor, model and task, from the newest run folder of
  the newest engine version. Runs of two folders are not mixed.
- Never counted: a launch that the records mark as the first after an install (the program builds its caches in it), a run
  that ended badly (a crash, a timeout, a wrong number of tokens), a run on another processor than the one asked for, and a
  run that failed the text check.
- On the CPU of an Android phone, a run does not count when the phone lowered the CPU's clock limit by more than 15 % during
  it, unless its record shows that the limit was free when the launch began (95 % of the maximum or more). It also counts
  for an input of 1,024 tokens or more (in an engine's own benchmark from LiteRT-LM
  v0.21.0, llama.cpp b13368, ExecuTorch v1.5.1 and ONNX Runtime GenAI 0.17.0 on) and, on the page of `./bench page`, on a
  phone of a device lab. Runs on the GPU and the NPU count at any fall. An iPhone lets no program read the limit.
- On `./bench page`, a CPU clock limit that fell more than 15 % from the start in a counted launch puts ※ beside
  the number. The note below the table gives the model, runtime and largest fall, or names the exceptions when
  most rows are affected. GPU and NPU runs are exempt. For runs that count, a lower clock limit during the run
  alone leaves the order intact. A fall in speed from pass to pass can take it away. A clock already low at the
  start has a separate note and can prevent a comparison.
- A cell of LEADERBOARD.md or DASHBOARD.md in which no run counts shows the middle of the runs that are out only for that
  limit. Without any of those it shows the middle of the launches that built the caches, but only if no other launch failed.
  If one did, the cell has no number and says why. If every launch failed, it has none either. Where it shows one of these two
  numbers, a note says which, and the number stands in no order.
- A cell without any number says why, in the same words in every table; the words stand in `scripts/reasons.py`. A row that
  is no longer measured on a device (`exclude-on=` in `matrices/dashboard-text-v1.cells`) keeps its last number in
  LEADERBOARD.md and on the page of `./bench page`, with the reason beside it; DASHBOARD.md shows the reason alone. A note in
  DASHBOARD.md names a newer run whose records were set aside.
- "ran with the file made for the GPU" beside a number of LiteRT-LM on a CPU: the page of the model names that file for the
  GPU (`FOR_THE_GPU` in `scripts/render_leaderboard.py`). The speed is measured and keeps its order, but it is not what the
  model does on that CPU with the right file. In two Galaxy S26 sessions with LFM3 1.7B and a 1K text, the median prompt speed of counted first passes with the GPU file was 5 % higher in one session and 11 % lower in the other than with the CPU file. Median reply speeds were 6 to 11 % higher. Check each model with its own CPU file. The note applies only to numbers that include runs with a GPU file.
- `llama-bench` repeats within one launch. On a phone one repetition counts, the first that had a whole pass before it (the
  first for the prompt, the second for the reply). On the Mac, Linux and Windows it is the middle one of three, from that
  repetition on.

## First launch and later launches

| Word | The pass it means | It is the number shown for |
|---|---|---|
| First ever | The first launch after an install, where the program builds its caches in it. | nothing, or a cell without other launches, with a note |
| Cold | The first pass of a new process. | text tasks on Android, and on Windows in launches of fewer than four passes |
| Warm | A later pass in the same process. | Mac, iPhone and Linux; text tasks on Windows in launches of four passes or more (option `--passes 5`): the middle one of passes 2 to 4; an engine's own benchmark (`native-benchmark-…`) where the run has a later pass |

[The rule](../methodology/fairness-rules.md#2-cold-and-warm-runs-are-reported-separately--). Load time is not part of any
speed or time above.

## Reading the colors on the page

Green and bold: the fastest number of the row, and every number too close to it to call. How close depends on the machine and the task.
Green goes by the numbers shown, and a ※ tells you when another value allowed by the measurements could take it away.
A row with one number has no green.
See the [table of widths](../methodology/widths.tsv) for each device, processor, metric and task. A width over 100 % gives no green.
A note explains why a colored number may still leave the order of the runtimes uncertain.

In short chats on the published Android phones the widths for reply speed, prompt speed and time to the first token are
5 %, 80 % and 40 % on the CPU, 15 %, 20 % and 15 % on the Galaxy S26 GPU, and 30 %, 25 % and 40 % on the NPU.
The prompt width describes how much the speed varies. The table gives the counts.
Phones listed in [unpublished.tsv](../devices/unpublished.tsv) use a separate table that your own runs write in your own checkout.

## Before you call one faster

To call a runtime faster, the tools require the same kind of processor (CPU, GPU or NPU), the same work and model
files of the same bits. If the state before the counted pass differs, the lead must still hold after allowing for
1.5 times the largest measured effect of that difference. The comparison says when this applies.

The runs must not overlap. In one session the gap between the medians must exceed the width for that test.
Across sessions the gap must exceed 10 % and the variation between sessions. First-token times must also differ
by more than 10 ms. With files of different bits the tools only say which number is better. A short chat's prompt
speed can get a color but cannot prove which runtime is faster. See the
[rules](../methodology/fairness-rules.md#1611-how-our-tables-read-these-rules).

On the leaderboard and dashboard, `⇡` means the runtime has a faster public form (another build, model file or setting that somebody measured, or that
its maker names), and this number was not measured in it. A note names the form and, where that is known, how much faster it was where it was measured.
`./bench compare` describes it beside the numbers.

On `./bench page`, follow “what was tried for each runtime” to see its fastest known public form on each kind of device,
with records of the releases, thread counts, settings and model files tried. Every speed measured with an older release or a
different file, thread count or setting carries ※ and has a note below the comparison table. Open a model's entry to see which trials
were made for one side only. The forms are listed in [fastest-forms.tsv](../methodology/fastest-forms.tsv).
