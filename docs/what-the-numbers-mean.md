# What the numbers mean

For anyone who reads a table or a page of this repository: what each number is, which runs stand behind it, and which way
is better. `LEADERBOARD.md` and `DASHBOARD.md` are not in the repository: `python3 scripts/render_leaderboard.py` and
`./bench dashboard` write them. `./bench page` makes one HTML page.

## Each number

| Number | What it is | Unit | Better | Detail |
|---|---|---|---|---|
| Prompt speed (prefill) | Prompt tokens read per second, as the engine reports it or as the test program times it (llama.cpp on a Mac and an iPhone, for one). LiteRT-LM stops this clock one step before the first token of the reply, the others at that token, so its figure is too high beside theirs. Before a tool here calls one runtime faster than another, it adds that step. | tok/s | higher | [measurement](../methodology/measurement.md#prefill-toks) |
| Reply speed (decode) | Tokens of the reply written per second after the prompt, from the same source. | tok/s | higher | [measurement](../methodology/measurement.md#decode-toks) |
| Time to first token | The wait for the first token of the reply, without loading the model. LiteRT-LM's is computed, not timed, on Android, on Windows and in its own benchmark: the prompt's time plus one average step. llama.cpp has none on Android and Windows. | ms | lower | [measurement](../methodology/measurement.md#ttft-time-to-first-token) |
| Memory | Mac and iPhone: `phys_footprint`, what the system charges the process while it answers (a few programs on a Mac, ExecuTorch among them: resident memory, loading included). Android: resident memory; the median leaves the loading out, the peak has it in. Windows: the peak working set. Linux: not measured. LEADERBOARD.md shows the median during a run, DASHBOARD.md the median and the peak, the page of `./bench page` the peak. | MB (2^20 bytes) | lower, but only for one runtime on one device, and not where a note says that the number is compared with nothing | [memory](../methodology/memory.md#peak-memory) |
| Memory of two runtimes | The number above cannot compare them. On a Mac and an iPhone it leaves out weights that a runtime maps from a file (llama.cpp, LiteRT-LM) and holds weights that it allocates (MLX). On a Mac, for LiteRT-LM, llama.cpp, MLX and Core AI, compare `mem_total_median_mb` or `mem_total_peak_mb` in `results/summary/device-runs.csv` (runs since 2026-11-25). LiteRT-LM's GPU rows from 2026-12-19, 15:00 UTC, to 2026-12-23 can read up to 73 % too high there: each launch built the GPU weight cache again. An iPhone has no such total. On Android the number leaves out a part of the GPU's memory, including most of it on a Galaxy S26 (Adreno). | MB (2^20 bytes) | lower | [memory](../methodology/memory.md#three-places-and-a-total-apple-2026-11-14), [Android](../methodology/android.md#gpu-memory-and-vmrss) |
| Bits | How finely the model file stores each weight, for the body of the model, its output layer and its token table. Fewer bits make a smaller file and can make its answers less exact. | bits per weight | – | [model list](model-list.md) |
| Text check | The text check looks for empty or broken replies, repetition and missing topic words. A run whose reply is empty or broken does not count, nor one whose prompt never reached the model. A reply that repeats itself or leaves the subject keeps its number, with the reason beside it and in no order. If the replies of all runtimes have the same fault, the order stands. If only the beginning of a reply was saved and it misses the subject, the run does not count. The check does not say that a reply is correct. Some runs are not checked and still count: an engine's own benchmark, which writes no text, many short chats on Android, and llama.cpp on an Android CPU. | pass, marked or fail | pass | [rules](../methodology/fairness-rules.md#12-a-number-whose-reply-fails-the-text-check-carries-the-reason-and-is-in-no-comparison--) |
| Spread | Highest minus lowest reply speed of the counted runs, divided by their median. Above 5 % it has a ⚠ in DASHBOARD.md, and in LEADERBOARD.md beside a warm speed. | % | lower | [rules](../methodology/fairness-rules.md#8-no-cherry-picking--) |

## Which runs count

- A number is the median of the counted runs of one device, engine, processor, model and task, from the newest run folder of
  the newest engine version. Runs of two folders are not mixed.
- Never counted: a launch that the records mark as the first after an install (the program builds its caches in it), a run
  that ended badly (a crash, a timeout, a wrong number of tokens), a run on another processor than the one asked for, and a
  run that failed the text check.
- On the CPU of an Android phone, a run does not count when the phone lowered the CPU's clock limit by more than 15 % during
  it, unless its record shows that the limit was free when the launch began (95 % of the maximum or more). It also counts,
  with the fall shown, for an input of 1,024 tokens or more (in an engine's own benchmark from LiteRT-LM
  v0.21.0, llama.cpp b13368, ExecuTorch v1.5.1 and ONNX Runtime GenAI 0.17.0 on) and, on the page of `./bench page`, on a
  phone of a device lab. Runs on the GPU and the NPU count at any fall. An iPhone lets no program read the limit.
  For runs that count, a lower clock limit during the run alone leaves the order intact. A fall in speed
  from pass to pass can take it away.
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

## Before you call one faster

Two numbers side by side are not yet an order. The tools say that a runtime is faster only when both numbers come from the
same place (CPU, GPU or NPU), the same work, the same state before the counted pass (or the lead is larger than 1.5 times what
that difference was measured to do at most, and the words say so) and model files of the same bits, when
their runs do not overlap, and when the medians are more than 5 % apart (more between two run folders; for the first token
also more than 10 ms). With files of other bits they only say whose number is the better one. The prompt speed of a short
chat gets no order. In the public Android short chats the widths for reply speed, prompt speed and time to the first token
are 5 %, 80 % and 40 % on the CPU and 15 %, 20 % and 15 % on the Galaxy S26 GPU. The prompt width describes how much the
speed varies. The [width table](../methodology/widths.tsv) gives the counts. All conditions:
[rules](../methodology/fairness-rules.md#1611-how-our-tables-read-these-rules).

`⇡` beside a number: the runtime has a faster public form (another build, model file or setting that somebody measured, or that
its maker names), and this number was not measured in it. A note names the form and, where that is known, how much faster it was where it was measured.
`./bench page` has a numbered note for it, `./bench compare` a sentence. The forms are listed in `methodology/fastest-forms.tsv`. A
number without the mark is not proven to be the fastest one: a form that nobody has measured gives no mark.
