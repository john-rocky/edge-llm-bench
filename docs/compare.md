# Compare one model across runtimes

`./bench compare` measures one model's LiteRT-LM, llama.cpp and MLX files that store the weights at the same number of
bits, in one session on one Mac, Linux computer or phone. Without `--device` it measures the computer it runs on.
The MLX files run in MLX's Swift package; no row of its Python package (mlx-lm) is in this repository yet.
On a Mac, an ExecuTorch file and a Core AI file of the model join them when the model list
([model-list.md](model-list.md)) has one at these bits. It has one only after the file's answers passed the list's check.

```bash
./bench compare --list
```

This prints the models that this computer can compare, with their download sizes. The first one is the one to begin with: it
is small, and its report can say which engine is faster. The others follow by size. `compare` takes the short name in the
first column as well as the full name. It also takes the full name of any other model on the Hugging Face Hub, and looks
for its files there.

Some comparisons cannot say which engine is faster, whatever the numbers are. Where that is known before the run, you read
it before you wait: the list has a star at the set and the reason under the table, and `--dry-run`, `--fetch` and the first
lines of a run say `No faster engine will be named for this`, why, and what to type instead.

## Files of your own

Give one file for each runtime and any name you like. Nothing is asked of the Hugging Face Hub then, and the report has
your name in its head:

```bash
./bench compare myteam/MyModel --set w4 --file litert-lm=/path/to/model.litertlm --file llama.cpp=/path/to/model.gguf
```

On a Mac, a third one can be `--file mlx-swift=/path/to/folder`. The bits are read from the files, and `--set` has to
name them. With one `--file` only, the other files are the listed ones of the model you name.

When llama.cpp has no file with the bits you want, its own tool makes one from a GGUF with 16-bit weights, which llama.cpp's
`convert_hf_to_gguf.py --outtype f16` writes from the model's folder:

```bash
llama-quantize --token-embedding-type q4_0 --output-tensor-type q4_0 MODEL-f16.gguf MODEL-Q4_0.gguf Q4_0    # --set w4
llama-quantize MODEL-f16.gguf MODEL-Q8_0.gguf Q8_0                                                         # --set w8
llama-quantize --token-embedding-type q8_0 --output-tensor-type q8_0 MODEL-f16.gguf MODEL-Q4_0.gguf Q4_0    # --set w4h8
llama-quantize --token-embedding-type q8_0 --output-tensor-type q4_0 MODEL-f16.gguf MODEL-Q4_0.gguf Q4_0    # --set w4e8
```

Without the two options, a Q4_0 file can keep 8 bits in its embedding. Then it is no file for `--set w4`. The last command works only for a
model whose output layer is not its embedding: where one table does both, the file has the bits of `--set w4h8`.

`--file executorch=/path/to/model.pte` and `--file core-ai=/path/to/folder` work on a Mac too. For these two, the
`config.json` of the model they were made from comes from the Hugging Face Hub, and for ExecuTorch its tokenizer too.

To set numbers that you have already beside the ones measured here, use `./bench check-against`
([check-against.md](check-against.md)).

### An old and a new file

Is your new file faster than the old one? Name the same runtime twice:

```bash
./bench compare Qwen/Qwen3-0.6B --set w8 --file litert-lm=/path/to/new.litertlm --file litert-lm=/path/to/old.litertlm
```

The report calls the two by their file names and says which one is faster, by the same rules as for two runtimes. The files
that the model list has for the other runtimes are measured beside them. This works for LiteRT-LM, llama.cpp and MLX, with
two files at most, on a Mac and on Linux. It does not work yet for a phone or on a Windows PC.

- One of the two files has to have the bits of `--set`. The other one may have any bits; the report names those of both.
- A LiteRT-LM file that was exported for one context length keeps it. When only one of the two is such a file, all engines run
  with its length.
- When the two are too near each other, the report calls neither one faster. There can still be a difference: a gain of less
  than 5 % is never told apart from chance, and on a computer that is not quiet a larger one is not either. The report says
  how large a gain has to be in your measurement.
- The report has the sha256 of both files, so you can tell later which ones they were.

## On a Mac

You need a Mac with Apple silicon and macOS 27 or newer, and the benchmark program: `./bench setup` downloads it
([setup.md](setup.md#mac)). A model file may take up to 60 % of the Mac's memory; a larger one is refused with both sizes.

```bash
./bench compare Qwen/Qwen3-0.6B --set w4 --dry-run
./bench compare Qwen/Qwen3-0.6B --set w4 --fetch
./bench compare Qwen/Qwen3-0.6B --set w4
```

`--dry-run` prints the files and the time a run takes, and measures nothing. `--fetch` downloads the model
files that are missing to `~/.cache/huggingface`. The last command measures and prints the report. Close heavy programs
before you start it. While it runs, it prints this:

```text
Qwen/Qwen3-0.6B with 4-bit weights, on this Mac: Apple M4 Max, 128 GB, macOS 27.0
  LiteRT-LM v0.21.0: Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm from litert-community/Qwen3-0.6B, 343 MB
  llama.cpp b12986: Qwen3-0.6B-Q4_0.gguf from ggml-org/Qwen3-0.6B-GGUF, 429 MB
  MLX (mlx-swift-lm ca661dc68): Qwen/Qwen3-0.6B-MLX-4bit, 317 MB

7 measurements, with a pause of 30 seconds before each new one so that the Mac cools down.
Each file runs 4 times per measurement. The first run is a warm-up and does not count.
On a quiet Mac with an M4 Max this takes about 4 minutes; other Macs take longer. If measurements have to be repeated, it can take up to 34 minutes.
Close heavy programs first: other work on the CPU, the GPU or in memory changes the numbers.
Everything the programs print is in results/raw/<date>-compare-<model>-<set>-<id>-mac/compare.log

1 of 7  Reference: a small model that is the same in every comparison, to show how fast this Mac is right now
        Writes … tokens per second.
2 of 7  LiteRT-LM reads a long text and writes an answer
        Reads … and writes … tokens per second. About 4 minutes left.
3 of 7  llama.cpp reads a long text and writes an answer
        Reads … and writes … tokens per second. About 3 minutes left.
4 of 7  MLX reads a long text and writes an answer
        The 3 counted runs were 14.8 % apart. Waiting 3 minutes, then measuring this file once more.
        Reads … and writes … tokens per second. About 2 minutes left.
```

Before the report, it says whether all checks passed. If not, it says which speed is missing, must not be used or is only
a rough one, and why. The last line says it again.
On a Mac the report also names, above that last line, the other programs that ran beside the measurements: those that were
there the whole time, and those beside single ones. The command looks once, just before each start, and names what takes 20 % of
a core or more. A program that starts later is not in it.

With [two files of one runtime](#an-old-and-a-new-file), each file is measured like a runtime of its own, in the order in which
you name them. The last line says for both tasks which file is faster.

Under each table stands which engine is faster, or why none is called so. Two of these reasons come from the Mac or from a clock:

- Other programs were busy beside a run. A program that takes a few percent of one processor core, such as an open browser, does
  not matter.
- An engine's speeds do not fit the time its runs took, or the engine with the higher prompt speed was not ahead with its first
  text. Then the engine reads its clock wrongly, or the Mac stood still.

An engine that had other programs beside it is called the faster one only when it leads by more than 10 %. It is called the slower
one only on a Mac's GPU or Neural Engine, when the other one leads by more than 10 %, or by more than 16 % where the programs took two
to four cores. Where they took more than four, and on every CPU, it is not called the slower one. A run that was made in Low Power
Mode has no speed at all.

The report cannot show whether an engine kept the prompt of an earlier run and did not read it again. Each run starts with an empty
context, but all runs of a measurement read the same text.

`compare.log` holds everything the programs print. `--verbose` prints it on the screen too. If a step fails, the command
prints the last lines of the log and stops with that step's exit code. After Ctrl-C, start the command again: a
comparison cannot be continued.

`--set` names the bits: `w4`, `w8` (the default), `w4e8` or `w4h8` ([model-list.md](model-list.md) has the table).

ExecuTorch and Core AI need more than their file:

- ExecuTorch runs its own program, `llama_main`. `./bench setup mac` does not install it:
  [executorch-arm-v1.md](executorch-arm-v1.md) names the release, under "Mac build". The `.recipe.json` of the export lies
  beside the `.pte`. How the files behind the stored ExecuTorch numbers were made is in
  [scripts/executorch/recipes](../scripts/executorch/recipes), one text for each file, and
  [executorch-arm-v1.md](executorch-arm-v1.md#recipes) says how to make one again. The prompt is written with the Python package `transformers`; `ET_PYTHON` can name a Python that has it.
- Core AI runs in the benchmark program, which knows a fixed set of models. A model it does not know is left out.
- macOS compiles a Core AI model at its first load, which can take minutes. The command loads the model once before its
  measurement. The longest time it announces has room for that, and no speed includes it.
- macOS keeps the compiled copy, which is about as large as the model, in
  `~/Library/Caches/coreai-cache/<macOS build>/yardstick/`. The run removes the copy it made. A copy that was there before
  stays, and then the first load is short.
- Every runtime gets a context of 2,048 tokens here, and both files bring theirs from the export (`max_context_length`).
  An ExecuTorch file must be exported for exactly 2,048. For Core AI, export with `--max-context-length 4096`. An export made
  with 2,048 gets caches of a fixed size from Apple's exporter, and the engine for the GPU does not load such a file. Caches
  that can grow take 2,048 tokens for this text whatever the limit is. The command reads this from the file before it
  measures: it refuses a `--file` that does not fit, and leaves out a Core AI file of the model list.

On a Mac, ExecuTorch runs on the CPU unless its file was exported for the GPU (the MLX delegate). The other runtimes run on
the GPU. The command says so on the screen and in the report: a CPU speed beside GPU speeds does not show which engine is
faster.

A run links the model files, also across volumes, and never copies them. The links are removed when it ends. On a Mac,
LiteRT-LM also writes caches while it runs, about as large as its file, and macOS the compiled copy of a Core AI model.
`--dry-run` and `--fetch` say how much space to expect.

The records are in `results/raw/<date>-compare-<model>-<set>-<id>-mac/`. To print the report again:

```bash
./bench compare --report results/raw/<date>-compare-<model>-<set>-<id>-mac
```

## On Linux (x86-64, CPU)

This compares LiteRT-LM and llama.cpp on the CPU of a Linux computer. You need x86-64, Python 3.11 or newer and `git`:
Ubuntu 24.04 and Debian 12 have them. On a small system, llama.cpp also needs `sudo apt install libgomp1`.

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/john-rocky/edge-llm-bench
cd edge-llm-bench
git sparse-checkout set --no-cone '/*' '!/results/raw/'
./bench setup
./bench compare Qwen/Qwen3-0.6B --set w4 --fetch
./bench compare Qwen/Qwen3-0.6B --set w4
```

`setup` downloads both engines (56 MB) to `~/.cache/edge-llm-bench` and checks that they start. `--fetch` does that too
when they are missing. The last command downloads nothing. It measures and prints the report, with the same lines on the
screen, the same `compare.log` and the same `--dry-run` and `--verbose` as on a Mac. `--dry-run` also says how much is
still to download, and whether the computer is busy now. The minutes it names are a guess from the size of the files.
Three things are different while it runs:

- Each measurement waits until the computer is quiet, for up to an hour. Every minute it says how busy the computer is
  now, which programs cause it, and when it gives up. Quiet means that other programs use 10 % of the engine's cores at
  most. Before the first measurement the load of the last minute counts too: a quarter of the cores at most.
- With other programs on half a core or more, the speeds stand, but the report may not say which engine is faster (the
  [fairness rules](../methodology/fairness-rules.md) say when). So the
  first start of the benchmark waits up to 5 minutes for less than half a core, and each later one up to 30 seconds. Then it
  runs all the same. With `--quick` there is no such wait.
- The engines use one thread per processor core, on one processor. The first lines and the report say how many. In a
  container that may use only a share of the processor's time (`docker run --cpus`), the command stops: the speeds would
  be those of the limit. Give the container whole cores: `docker run --cpuset-cpus=0-7`.

First each engine answers four short questions, such as the capital of France. When a file gets most of them wrong, or an
answer does not end, the command stops before it measures anything: the speed of such a file says nothing. Both engines take
the likeliest word at each step, so a file gives the same answers each time on the same computer.
When all four answers are the same, the question did not reach the model: look at the chat template in the file. When an
engine stops with an error here, the last lines on the screen have the error.

The long text and its reply have to fit into 2,048 tokens. Some models cut a text into more tokens than others:
SmolLM2-360M makes 1,883 of this one, and only 1,792 leave room for the reply. The command counts them before it measures
anything. It then leaves out the long text, says so with both numbers, and measures the rest. The report still names the
faster engine, and because one number is missing the command exits with 2.

For its own benchmark, `native-benchmark-1024x256`, each engine starts three times, and the two take turns: the one that
goes first changes with every round. A start runs the benchmark four times. Its number is the median of runs 2 to 4; the
first run never counts. The speed in the table is the median of the starts. The records keep every run.

The report names a faster engine only when all of this holds:

- three starts of each engine count, and they took turns;
- the slowest start of the faster engine is above the fastest start of the other one;
- the medians are more than 5 % apart. For the prompt this has to hold for every value that LiteRT-LM's speed can have: its own
  speed stops before the first token of the answer, and that token's time is known only as "at most";
- both engines had the same context length. The usual one is 2,048 tokens. Many files for LiteRT-LM are made for another
  one, such as 4,096, and keep it. The command reads it from the file before the run and gives llama.cpp the same in the
  benchmark. The title of the table says which one it was;
- no reply is shorter than 32 tokens;
- no engine was still getting faster, or slower, in all three of its starts (its last run more than 5 % away from the first
  one that counts).

With [two files of one runtime](#an-old-and-a-new-file), each file starts three times, in turns with the other files. Each one
answers the four short questions first.

Other programs are also watched while an engine runs. When they take more than 10 % of its cores in one of the runs that
count, that start does not count, and its round runs once more at the end, with both engines. When a row still lacks a
start, no engine is called faster, the command exits with 2, and its last line names the engine and the task.

What this cannot see: an engine that something else slowed down in every one of its starts, without using much of the
processor, looks the same as a slower engine. An engine that reports its speeds up to a tenth too high looks like a faster one.
When a result surprises you, run the command again at another time.

Two words change this:

- `--quick` starts each engine once. The report then has the numbers and their ratio, and does not say who is faster.
- `--now` does not wait. When the computer is busy, the engines run all the same, but every line of the report says `not a
  result: the machine was busy`, no engine is called faster, and the command exits with 2.

A start in which the engine ended early is treated in the same way. So is one whose speeds do not fit the time its runs
took: the computer stood still, or the engine reads its clock wrongly. In the benchmark the times for the prompt and the answer
have to add up to the time of the run, to a tenth of each and 0.02 seconds. Where they do not in half of the runs, that speed is
no result: it stands in the table, it is in no order, and the command exits with 2. A wrong speed of the prompt alone can stay
unseen when the model reads the prompt in a fraction of a second.
The comparison ends when LiteRT-LM's CPU library, XNNPACK or YNNPACK, left more than half of the model's operations to slow
code. The report says how many operations the library took.

The report differs from the one on a Mac:

- The first table is the benchmark, with both engines. `First token ms` is the time from the start of the prompt to the first
  token of the answer. Which engine reads faster is judged by it.
- llama.cpp also has a table for the long text, from one start. LiteRT-LM does not: its Python package does not report how
  fast it reads a text.
- So of LiteRT-LM's answers only those to the four short questions are checked. The report says how many were right, and
  how llama.cpp's answer to the long text starts. The check also looks for jumbled words, such as `the of`; it finds about
  half of the answers that are nothing else.
- MLX is left out.

Each comparison has a folder of its own in `~/.cache/edge-llm-bench/compare/`, with the records and `compare.log` in it.
To print the report again:

```bash
./bench compare --report ~/.cache/edge-llm-bench/compare/<date>-compare-<model>-<set>-<id>-linux-cpu
```

For a comparison that was stopped it says after how many measurements. There is no report then.

## On a phone

The phone is attached to a Mac. It works with these phones. One with another model number is refused before anything runs on it:

| `--device` | Model number |
|---|---|
| `s26` | SM-S942Q |
| `pixel8a` | Pixel 8a |
| `pixel11pro` | Pixel 11 Pro |
| `iphone18pro` | iPhone19,2 |

`adb shell getprop ro.product.model` prints the number of an Android phone.

An Android phone needs:

- `adb`, and the engines on the phone: `./bench setup android` puts them there ([setup.md](setup.md#android)). It also
  writes the phone's serial into `~/.config/edge-llm-bench/device_ids.json`, where `--device` finds it:
  `{"s26": {"serial": "<adb serial>"}}`.
- The Python package `huggingface_hub`, for the model downloads.
- A size table: a text file with one line per phone, the device name, a tab, and the size in bytes of the largest model
  file that phone has run. Larger files are left out.

An iPhone needs BenchmarkApp installed ([setup.md](setup.md), the iPhone part), and its `udid` and `coredevice` ids in
`device_ids.json`. It needs no size table.

```bash
printf 's26\t4000000000\n' > ~/phone-sizes.tsv
export BENCH_PHONE_SIZE_LINE=~/phone-sizes.tsv
./bench compare Qwen/Qwen3-0.6B --set w8 --device s26 --dry-run
./bench compare Qwen/Qwen3-0.6B --set w8 --device s26
```

The report of an Android phone shows the speeds of both engines and names no faster one yet: llama.cpp makes a run to warm up
first there, and LiteRT-LM does not. The command says so before it starts.

The phone run starts in the background. The command prints its process id, its log file, and the `--report` command for
the end. MLX does not run on Android, so an Android report has LiteRT-LM and llama.cpp. ExecuTorch joins them when the
listed file and its prompt are in `models/executorch` ([executorch-arm-v1.md](executorch-arm-v1.md)); another file under the
same name is left out. Core AI is left out on the iPhone: nothing checks yet which Core AI model lies on the phone.

## The report

This is the layout of a Mac report. The speeds are replaced by `…`: this repository publishes no speed table across
runtimes, so run the command to get yours.

```
Qwen/Qwen3-0.6B w4 | mac Mac16,9 | long-context-1024-gen256 | ctx=2048 | prompt=noref-2026-10-19 | 2026-12-22-compare-qwen3-0.6b-w4-d930b4c9-mac
| Runtime | Warm prefill tok/s | Warm decode tok/s | Warm n | Decode spread % | Text check | File | Bits |
|---|---:|---:|---:|---:|---|---|---|
| litert-lm | … | … | 3 | … | 0 fail / 4 checked | litert-community/Qwen3-0.6B/Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm | body 4, head 4, embedding 4; 4.5 bits/weight |
| llama.cpp | … | … | 3 | … | 0 fail / 4 checked | ggml-org/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_0.gguf | body 4, head 4, embedding 4; 4.5 bits/weight |
| mlx-swift | … | … | 3 | … | 0 fail / 4 checked | Qwen/Qwen3-0.6B-MLX-4bit | body 4, head 4, embedding 4; 4.25 bits/weight |
LiteRT-LM / llama.cpp (litert-community/Qwen3-0.6B/Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm / ggml-org/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_0.gguf): prefill …x, decode …x
LiteRT-LM / mlx-swift (litert-community/Qwen3-0.6B/Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm / Qwen/Qwen3-0.6B-MLX-4bit): prefill …x, decode …x
```

| Column | Meaning |
|---|---|
| Prefill tok/s | Prompt tokens read per second, the median of the counted runs |
| Decode tok/s | Answer tokens written per second, the median of the counted runs |
| Warm n, n | How many runs were counted |
| Decode spread % | The fastest counted run minus the slowest, as a share of the median. A wide spread means the runs disagree: measure again |
| Text check | How many answers are empty or meaningless. `unchecked` stands on the benchmark task, which writes no answer. An answer that repeats itself or is off the question does not fail: the reason stands beside the speed, and no order is read from that speed unless every runtime has the same reason |
| Bits | The bits read from the file: body, output head, token embedding |
| Regime (phone) | `warm`: the engine had already run once in that process. `cold`: each run is a new process |
| CPU-capped runs (phone) | Runs during which the phone lowered its CPU clock |

The lines under a table are ratios: 1.20x means LiteRT-LM was 1.2 times as fast as the other runtime. A line that
starts with `Failed:` is a run that ended without a record, so its file was measured with fewer runs. A Mac report ends
with the engine versions that ran. When this checkout expects other versions, that line names them too. A row of
ExecuTorch or Core AI has a line of its own there: the version, whether it ran on the GPU or the CPU, and what else is
different from the other rows.

Under each ratio stand two lines, one for the prompt and one for the reply. Each says which runtime is faster, or why these
numbers do not decide it, for example `reply: mlx-swift is faster (same bits)` or `prompt: no order: one side has fewer than
3 counted passes`. A ratio followed by `(≠ … / …)` compares two numbers that were not measured alike.

Where a runtime has a faster public form than the one that runs here, the plan and the report name it, with how much faster it was
where somebody measured it ([what the numbers mean](what-the-numbers-mean.md#before-you-call-one-faster)).

With the Mac and iPhone programs released up to 19 December 2026, the benchmark task names no faster runtime against
LiteRT-LM: there LiteRT-LM's own benchmark loads the model again for every run, the others do not. On a Mac no runtime is
called faster for a model file of 12 GB or more either: it heats the Mac, and the runtimes do not take turns. LiteRT-LM is
set against each of the others, so a set without a file for it has speeds and no ratio.

Each file runs two tasks. `long-context-1024-gen256` reads a text that is 1,100 to 1,650 tokens long, depending on the
model. It writes up to 256 tokens, and the answer is checked. `native-benchmark-1024x256` is the engine's own benchmark
at exactly those counts. An Android phone runs the first task, and the second too for a model whose entry in the model
list has `native_rows`; ExecuTorch and Core AI run only the first. On a Mac, each file runs four times per task, and the
first, cold run is not counted. On a phone every start of LiteRT-LM or llama.cpp answers the text twice, with a rest between,
and the second answer counts.

Why is LiteRT-LM slower here? Where it is behind, a report from an Android phone or a Linux computer has the finished command
for the place where it is furthest behind, just above its last lines: `./bench profile <record> --beside llama.cpp`. It runs
both again under a profiler and writes one HTML page that says where the time went. `./bench profile <the comparison's folder>` does the same.
The page's last lines have the command that runs a repaired model file beside the old one. Rows of a Mac or an iPhone cannot
be profiled this way yet ([profiling-subcommand-design.md](profiling-subcommand-design.md)).

Compare numbers inside one report only. The same device can differ by 16 to 25 % between two sessions.

## What it refuses

Before it measures:

- Fewer than two files have these bits. There is nothing to compare.
- A `--file` stores other bits than `--set` names. The bits are read from the file, not from its name. Of two files for one
  runtime, one may have other bits.
- Two files for one runtime have the same content. Or they are LiteRT-LM files that were exported for different context lengths.
- A model file is missing. The message has the `--fetch` command to run.
- The name is not in the list, and the Hugging Face Hub has no such model or it is gated. The message has the names that
  look most like it.
- A file is larger than 60 % of the computer's memory, or an Android phone has no line in the size table.
- The Mac's disk would have less than 5 GB left beside LiteRT-LM's caches.
- The phone is busy, or an engine is not on it. The message or the log file names what is missing.
- `--file` names an ExecuTorch or Core AI file that this Mac cannot run. A listed one is left out instead, with one line
  that gives the reason, and the other files are measured.

In the report:

- A file whose answers all failed the text check gets no speed and no ratio, on the benchmark task too. The table gives
  the reason. A fast wrong answer is not a result.
- A benchmark run with other token counts than 1,024 and 256 gives its file no speed on that task.
- When the counted runs of a file read at speeds more than 5 % apart, the ratio line has no prefill ratio and says so.
- The command prints the table, says `Not all checks passed` and exits with 2 when a speed is missing or must not be used:
  a run did not finish, a reply is broken or off the question or could not be checked, the speed an engine reports does not
  fit the time its runs took, the computer was busy, or an iPhone was already hot when a run that counts began.
- When the runs or starts of an engine lie more than 5 % apart, the command exits with 0, but that speed is marked
  `(rough)`, the last line names it, and how many times as fast an engine is, is said as a range. Run the command again
  when the computer is quiet.
- When every number may be used, the last line says `All checks passed`. On Linux it then says which engine is faster, or why
  neither is called so.
- `--report` on the folder of a comparison ends with the same last line and the same exit code.
- A phone session that did not pass its own start checks exits with 2, and its numbers are not a comparison.
