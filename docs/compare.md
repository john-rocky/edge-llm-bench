# Compare one model across runtimes

`./bench compare` measures one model's LiteRT-LM, llama.cpp and MLX files that store the weights at the same number of
bits, in one set of runs on one Mac, Linux computer, Windows PC or phone. Without `--device` it measures the computer it
runs on. The MLX files run in MLX's Swift package, not in its Python package (mlx-lm).
On a Mac, an ExecuTorch file and a Core AI file of the model join them when the model list
([model-list.md](model-list.md)) has one at these bits. It has one only after the file's answers passed the list's check.

On a new Mac, run `./bench forms --plan` to check space and time, then `./bench forms` once while the Mac is quiet.
To try just two models, use `./bench forms --models q06,e2b`. The plan also lists
more LiteRT-LM models you can choose by name.
The plan and report name the faster files or settings that `compare` uses at the same bits unless you add `--default-forms`.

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

19 measurements, with a pause of 30 seconds before each new one so that the Mac cools down.
Each file starts 3 times per task, in turns.
Each start has 4 runs. Only runs 2 to 4 count toward the speed.
On a quiet Mac with an M4 Max this takes about 12 minutes. Allow up to 89 minutes on a slower Mac.
Close heavy programs first: other work on the CPU, the GPU or in memory changes the numbers.
Everything the programs print is in results/raw/<date>-compare-<model>-<set>-<id>-mac/compare.log

1 of 19  Reference: a small model that is the same in every comparison, to show how fast this Mac is right now
        Writes … tokens per second.
2 of 19  LiteRT-LM reads a long text and writes an answer
        Reads … and writes … tokens per second. About 11 minutes left.
3 of 19  llama.cpp reads a long text and writes an answer
        Reads … and writes … tokens per second. About 10 minutes left.
4 of 19  MLX reads a long text and writes an answer
        Reads … and writes … tokens per second. About 10 minutes left.
5 of 19  MLX reads a long text and writes an answer
```

After the reference, the files take turns on the long text. With three files the order is A B C, C B A, A B C.
Then they do the same on their own benchmark. The estimate includes the pauses, 60 seconds for a large file.
Add `--quick` for one start per file per task, about four minutes here. That gives speeds and ratios without naming a faster engine.

Before the report, it says whether all checks passed. If not, it says which speed is missing, must not be used or is only
a rough one, and why. The last line says it again.
On a Mac the report also names, above that last line, the other programs that ran beside the measurements: those that were
there the whole time, and those beside single ones. The command looks once, just before each start, and names what takes 20 % of
a core or more. A program that starts later is not in it.

With [two files of one runtime](#an-old-and-a-new-file), each file is measured like a runtime of its own, with the second round in reverse order.
When the numbers decide it, the last line says which file is faster.

Under each table stands which engine is faster, or why none is called so. Three of these reasons come from the Mac or from a clock:

- Other programs were busy beside a run. A program that takes a few percent of one processor core, such as an open browser, does
  not matter.
- Another program used the GPU while an engine ran on it, a video or another model for example. From 1 % of the time on no engine is
  called faster, however large the difference is. Close that program and measure again. What macOS itself needs to draw the screen is
  far less (0.2 % on the Mac where we counted it).
- An engine's speeds do not fit the time its runs took, or the engine with the higher prompt speed was not ahead with its first
  text. Then the engine reads its clock wrongly, or the Mac stood still.

On a Mac's GPU or Neural Engine, a runtime needs a lead of more than 10 % to be called faster if other programs kept one
processor core or more busy beside it.
To call it slower, the other runtime must lead by more than 10 %, or more than 16 % for two to four cores of other work.
For a short chat's prompt speed and first token, the other runtime must lead by more than 25 %.
Where other programs took more than four cores, the start does not count.

On a CPU, other programs add no margin to the faster runtime. To call a runtime slower, the lead must exceed the usual
margin combined with the largest loss measured for that CPU, runtime, thread count, task and load (`devices/beside-cost.tsv`).
The loss must come from at least five launches. So far the table covers some runtimes on three computers, with up to two
cores of other work. Everywhere else a runtime with other programs beside it is never called slower on the CPU, unless the
next rule allows it.

On any processor, if fewer than half the launches had other programs beside them, an order can also stand without
these margins or a measured loss. It must hold however fast those launches would have been alone. A run that was made in
Low Power Mode has no speed at all.

What this cannot see is whether an engine reused a prompt it had already read. Each run starts with an empty
context, but the text stays the same. The list of other programs also misses any that start after the check.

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
  With `llama_main`, each turn starts four processes, one per run. In runs 2 to 4 each process writes an extra answer
  before timing the next one. A build that uses `et_llama_passes` runs all four in one process.
- Core AI runs in the benchmark program, which knows a fixed set of models. A model it does not know is left out.
- macOS compiles a Core AI model at its first load, which can take minutes. The command loads the model once before its
  first measurement. The longest time it announces has room for that, and no speed includes it.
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
An old two-processor server took almost twice as long, and the screen does not say how many minutes are left.
Three things are different while it runs:

- Each measurement waits until the computer is quiet, for up to an hour. Even before the first start that writes the
  cache, the screen says every minute how busy the computer is, which programs cause it and when it gives up.
  Quiet means that other programs use 10 % of the engine's cores at
  most. Before the first measurement the load of the last minute counts too: a quarter of the cores at most.
- With other programs on half a core or more, the speeds stand, but the report may not say which engine is faster (the
  [fairness rules](../methodology/fairness-rules.md) say when). So the
  first start of the benchmark waits up to 5 minutes for less than half a core, and each later one up to 30 seconds. Then it
  runs all the same. With `--quick` there is no such wait.
- The engines use one thread per processor core, on one processor. The first lines and the report say how many. In a
  container that may use only a share of the processor's time (`docker run --cpus`), the command stops: the speeds would
  be those of the limit. Give the container whole cores: `docker run --cpuset-cpus=0-7`.

LiteRT-LM on the CPU keeps its weight cache. The launch that wrote it does not count. Before the questions, a missing
cache gets one extra start of the benchmark, including all four runs. The estimate includes that time. The records keep
the start. Only a start that the log and the unchanged file show loaded the weights can contribute a number.

On Linux and Windows, allow about the size of each LiteRT-LM file again per package version, plus 5 GB free. The bench
keeps the weights under `~/.cache/edge-llm-bench/cpu-weights` in your home folder. The package version, its checksum and
the model's checksum pick the folder. Removing a comparison's links leaves the weights in place. After the last copy
of the model is removed or replaced, the next fetch or comparison clears its weights.

Each engine then answers four short questions, such as the capital of France. When a file gets most of them wrong, or an
answer does not end, the command stops before it measures anything: the speed of such a file says nothing. Both engines take
the likeliest word at each step, so a file gives the same answers each time on the same computer.
When all four answers are the same, the question did not reach the model: look at the chat template in the file. When an
engine stops with an error here, the last lines on the screen have the error.

The long text and its reply have to fit into 2,048 tokens. Some models cut a text into more tokens than others:
SmolLM2-360M makes 1,883 of this one, and only 1,792 leave room for the reply. The command counts them before it measures
anything. It then leaves out the long text, says so with both numbers, and measures the rest. The report still names the
faster engine, and because one number is missing the command exits with 2.

For its own benchmark, `native-benchmark-1024x256`, each engine has three counted starts, and the two take turns: the one that
goes first changes with every round. A start runs the benchmark four times. Its number is the median of runs 2 to 4; the
first run never counts. The speed in the table is the median of the starts. The records keep every run.

To pick an engine, take the highest number under `Warm decode tok/s` when you wait for long answers, and under
`Warm prefill tok/s` when you send long texts. Compare the engines within one table: another table has another task.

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
have to add up to the time of the run, to a tenth of each and 0.02 seconds; a run of llama.cpp may take 0.05 seconds longer, for
the request to its server. Where they do not in half of the runs, that speed is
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

## On a Windows PC

You need Windows 10 or 11 on an Intel or AMD processor, [Git](https://git-scm.com/downloads/win) and 64-bit
[Python](https://www.python.org/downloads/windows/) 3.11 or newer. Nothing is built, and you need no administrator
rights. llama.cpp also needs Microsoft's Visual C++ runtime, which most PCs have. Where it is missing, `setup` stops and
names its installer, which does ask for administrator rights.

Choose first: to hear which engine is faster on the CPU, type `--threads 8` at the end of the last line. Without it each engine
takes its own number of threads, and the report names no faster engine there. Take a smaller number on a PC with fewer than
8 cores. With more, 8 is still a fair choice: both engines get the same. The GPU is not affected. Then type these lines in PowerShell or in a cmd window:

```
git clone --depth 1 --filter=blob:none --sparse https://github.com/john-rocky/edge-llm-bench
cd edge-llm-bench
.\bench.cmd setup windows
.\bench.cmd compare Qwen/Qwen3-0.6B --set w4 --fetch
.\bench.cmd compare Qwen/Qwen3-0.6B --set w4
```

The report is printed in the same window. The line above it, `This report again:`, has the command that prints it once more.

How to read it: the report says who is faster on the GPU and who on the CPU, each for reading the prompt and for writing the
answer. It names no winner for the whole PC. To pick one, take the highest number under `Warm decode tok/s` when you wait for
long answers, and under `Warm prefill tok/s` when you send long texts, from any row without `(rough)` or `(not ranked)`.
When the last line begins with `Not all checks passed`, it names the rows that it is about. The others stand.
When it begins with `Everything was measured`, every number may be used, except that the speeds it names are in no order or rough.
Do not build the browser page while the comparison measures: that makes the PC busy.

`setup` downloads LiteRT-LM's Python package and the llama.cpp programs, checks them, and unpacks them in the checkout.
That is 89 MB, and 656 MB more when the PC has an NVIDIA GPU. `--fetch` downloads 772 MB of model files to
`.cache\huggingface` in your user folder. Unpacked, the programs take 0.2 GB, or 1.1 GB with an NVIDIA GPU. The last
line measures and prints the report. Until `setup` has run, the checkout has no `docs` and no `next` folder.

On a laptop with an RTX 5080 Laptop GPU, `setup` took 80 seconds, `--fetch` 31 seconds and the last line 17 minutes. The time
still to go is printed after the first four starts. On a busy PC the last line takes longer. Two words at its end make it shorter:

- `--quick` starts each engine once for a task instead of three times. That report has the numbers and does not say who is
  faster.
- `--minutes 15` begins no start that would end later than 15 minutes from now. The report names the starts that did not
  run.

It measures LiteRT-LM and llama.cpp, each on the CPU and on the GPU. MLX does not run on Windows. On an NVIDIA GPU of the
GTX 16 or RTX 20 series or newer, with driver 580 or newer, llama.cpp uses CUDA. On any other GPU it uses Vulkan.
LiteRT-LM answers the text prompt through the chat API of its Python package, and its replies are checked like those of
llama.cpp.

On the CPU each engine takes its own default number of threads: 4 in LiteRT-LM, one per core in llama.cpp. The report then
prints both speeds and does not say which engine is faster, because the settings are not the same. With `--threads 8` at
the end of the line both engines run with 8 threads, and the report can say who is faster at that number.

LiteRT-LM on the CPU keeps its weight cache. The launch that wrote it does not count. If the cache is missing,
one extra start of the benchmark comes before all the turns, even with `--quick`. It takes time out of `--minutes`.
Allow about the model file's size again per package version, plus 5 GB free, as [on Linux](#on-linux-x86-64-cpu).
The benchmark, the chat and the short questions share those weights. A start without a confirmed load gets a reason
in place of a number. The GPU comparison still runs with its cache off.

Each engine has three counted starts for a task, and the two take turns: the one that goes first changes with every round. A
start runs the task four times. Its number is the median of runs 2 to 4; the first run never counts. The speed in the
table is the median of the starts. The records keep every run.

After the timed runs of the text prompt, each engine answers four short questions, once on the CPU and once on the GPU. A
row gets no speed when an answer has not ended after 1,024 tokens (`the answer was cut`). It gets none either when an answer
repeats itself, when fewer than two of the four are right, or when the GPU gets one wrong that the same file answers rightly on
the CPU (`the answer was wrong`). A small model can answer one wrongly on both. The row then keeps its speed, and the table
says so beside it: `4-bit file, wrong answer to 1 of 4 short questions`. A line under the tables has the answer, and what the
8-bit file of the same model said. The records keep every answer.

A text prompt that leaves no room for the reply in the 2,048 tokens is left out for both engines, as on Linux. The first start
finds it out and prints both numbers. The benchmark then runs as usual, the four questions behind it, and the command ends with
exit code 2.

Plug a laptop in and close heavy programs before you start. WSL (Linux on Windows) is one of them: `wsl --shutdown` stops
it. Each start waits for the PC to be quiet: other programs use less than 25 % of the processor and 10 % of the GPU. It
waits up to 15 seconds for that, and longer when earlier starts did not need theirs.

With other programs on half a core or more beside a start on the CPU, or one core beside a start on the GPU, the speeds stand,
but the report may not say which engine is faster. That is read in the second before the start and while it runs; of the three
runs that count, the middle one's number is taken. So the first start waits up to 5 minutes for less, and each later one up to
30 seconds. When the PC does not get that quiet once, the later starts do not wait for it.

A start on a busy PC does not count. The PC was busy when it was not quiet right before the start, when other programs
took 25 % of the processor or more during one of the counted runs, or when the GPU was at work after the engine had ended.
Up to two rounds of a task that had such a start run once more, with both engines, so that the two still take turns. So
does a round with a start whose speeds do not fit the time its runs took. When fewer than two such rounds are there, one with
half a core or a core of other programs beside it, as above, runs once more too, and the quieter of its two tries counts. The
report lists each of these starts, and a row without any other start says `busy` in place of the speeds. When the PC's load
could not be read at a start, the report lists that start as `Not known`, and its row has no order. When a row lacks one of
its three starts, no engine is called faster there. The last line of the report then says `Not all checks passed` and names
the row, and the command ends with exit code 2. Close the programs and type the last line again. When the PC runs on its
battery or saves power, the report says so, in its last line too. No Windows setting is changed.

The report starts with the PC: Windows, processor, GPUs with their drivers, memory and power. Under each table it says
which engine is faster, CPU beside CPU and GPU beside the same GPU. On the GPU each engine takes the way its released program
has, and the sentence names both: LiteRT-LM through WebGPU, llama.cpp through CUDA or Vulkan. It names a faster one only when
all of this holds:

- three starts of each engine count, they took turns, and the prompts and answers have the same length within 10 %;
- on the CPU, both engines ran with the same number of threads (`--threads`);
- LiteRT-LM's CPU libraries, or the GPU, took at least half of the operations for writing the answer, by the engine's log;
- LiteRT-LM's log or its model file says which context it made, and no reply is shorter than 32 tokens. The usual context is
  2,048 tokens. A LiteRT-LM file that is made for another one keeps it, and llama.cpp gets the same. The title of the table
  says which one it was;
- the slowest start of the faster engine is above the fastest start of the slower one;
- the medians are more than 5 % apart, and for the prompt the first tokens also come more than 10 ms apart. For the prompt this
  has to hold for every value that LiteRT-LM's speed can have: its own speed, which the table shows, stops before the first
  token of the answer, and that token's time is known only as "at most".

A start has no number at all when the engine made another context than the one it was asked for, or when the speeds
it reports are far from the time the run took: by half of it or more. Smaller gaps are judged like this. In the benchmark the
rule is that of [Linux](#on-linux-x86-64-cpu): the times for the prompt and the answer add up to the time of the run, or that
speed is no result and the command exits with 2. On the long text, runs that took up to a quarter longer than the engine's own
time for the prompt, or for the answer, leave that speed in the table with the mark `(not ranked)`. It is in no order, and the
last line says how much lower it can be. That alone does not change the exit code, and the other rows are as good as without it.
On a laptop with a Core Ultra 9 386H, LiteRT-LM on the CPU got this mark in three comparisons of three: 0.4 to 0.6 s of each run are
in neither of its speeds, and we do not know yet what it does in them. Measuring again is not expected to change it. A longer gap is no result, as in the benchmark. A wrong
speed of the prompt alone can stay unseen when the prompt is a small part of the run, as on a fast GPU. When LiteRT-LM's log of
a start is gone or does not say how much of the model ran there, no engine is called faster there, and the command exits with 2.

What this cannot see: an engine that something else slowed down in every one of its starts, without using much of the processor,
looks the same as a slower engine. So does one that shared the GPU with another program only while it ran: the GPU's load is read
before and after a start, not during it. When a result surprises you, run the command again at another time.

LiteRT-LM has two libraries for the CPU, XNNPACK and YNNPACK. The report says which of them ran, from the engine's log.
The Windows records in this repository come from a LiteRT-LM program built from source, which has no YNNPACK
([windows/README.md](../windows/README.md)). The Python package has it. Do not compare your numbers with those records.

The records are in `.cache\edge-llm-bench\compare` in your user folder. The command prints the line that shows the report
again. The report names no folder of yours, so you can paste it into an issue. Of the programs that kept the PC busy it names
those of Windows. Any other stands there as `another app`; its name is in `other-programs.local.txt`, beside the records. To
remove everything, delete the checkout, that folder and the model files.

## On a phone

For a weekly comparison on your own Android phone, including models outside this table, see [the USB guide](weekly-on-your-phone.md).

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
`device_ids.json`. It needs no size table. With the phone connected, run these commands on the Mac.

```bash
./bench compare Qwen/Qwen3-0.6B --set w4 --device iphone18pro --dry-run
./bench compare Qwen/Qwen3-0.6B --set w4 --device iphone18pro
```

The iPhone starts each file three times per task, reversing the order in the second round as on the Mac.
With `--quick` it starts each file once per task and gives speeds without naming a faster engine.

For an Android phone with a size table, use these commands.

```bash
printf 's26\t4000000000\n' > ~/phone-sizes.tsv
export BENCH_PHONE_SIZE_LINE=~/phone-sizes.tsv
./bench compare Qwen/Qwen3-0.6B --set w8 --device s26 --dry-run
./bench compare Qwen/Qwen3-0.6B --set w8 --device s26
```

On Android the report can name the faster engine on the same processor. When each launch answers twice, it
checks the second answer against the stored text and the launch clock. An empty reply, a loop or jumbled words
can rule out an order even when the engine's own text check passed.

The report divides each token count by its speed and adds the prompt and reply times. It compares that sum with
the elapsed time less loading and the interval between the two starts, which includes the rest. If the speeds
do not fit or a clock reading is missing, the report says why it cannot name a faster engine.

The launch also includes work outside the engine's timers. In older Android logs of LiteRT-LM the time left for
the second answer was up to 1.43 times the sum for long texts taking under 10 seconds by the engine's speeds,
and up to 1.72 times for longer runs. The report uses those limits for both engines and the wider one for short
chats. It allows another 0.052 seconds for rounding. A lead smaller than this room for error carries a warning.
The clock checks both speeds together, so a mistake in just one can be harder to see.

On either phone, the CPU, GPU and NPU need a nominal start on every launch for an order. Android can still
give an order when the state is missing. A counted run that starts hot rules out an order and makes the
command exit with 2. Hot means serious or critical on an iPhone, severe or higher on Android, or an
unrecognized state. The order line gives the reason. Heat that comes during a run is the engine's own work, so
the order stands and its line names the heat at the end.
The line marks a CPU clock limit as on the results page. A clock limit that falls after a free start can still count. A phone that started with its CPU
clock already held down can have speeds without an order.

What this cannot see is which other apps used the phone's processor during a run. A cool start alone cannot tell
you whether an app slowed the engine down. If a speed surprises you, close other apps and run the comparison again.

The phone run starts in the background. The command prints its process id, its log file, and the `--report` command for
the end. MLX does not run on Android, so an Android report has LiteRT-LM and llama.cpp. ExecuTorch joins them when the
listed file and its prompt are in `models/executorch` ([executorch-arm-v1.md](executorch-arm-v1.md)); another file under the
same name is left out. Core AI is left out on the iPhone because nothing checks yet which Core AI model lies on the phone.
Below the tables, each phone report names the engine versions, who built them (the maker's package or our own build),
the CPU threads and settings known to differ from the maker's defaults in the [settings table](../methodology/engine-settings.tsv).
Missing details say `not recorded`.

## The report

This is the layout of a Mac report. The speeds are replaced by `…`: this repository publishes no speed table across
runtimes, so run the command to get yours.

```
Qwen/Qwen3-0.6B w4 | mac Mac16,9 | long-context-1024-gen256 | ctx=2048 | prompt=noref-2026-10-19 | 2026-12-22-compare-qwen3-0.6b-w4-d930b4c9-mac
| Runtime | Warm prefill tok/s | Warm decode tok/s | Warm n | Decode spread % | Text check | File | Bits |
|---|---:|---:|---:|---:|---|---|---|
| litert-lm | … | … | 3 | … | 0 fail / 12 checked | litert-community/Qwen3-0.6B/Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm | body 4, head 4, embedding 4; 4.5 bits/weight |
| llama.cpp | … | … | 3 | … | 0 fail / 12 checked | ggml-org/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_0.gguf | body 4, head 4, embedding 4; 4.5 bits/weight |
| mlx-swift | … | … | 3 | … | 0 fail / 12 checked | Qwen/Qwen3-0.6B-MLX-4bit | body 4, head 4, embedding 4; 4.25 bits/weight |
LiteRT-LM / llama.cpp (litert-community/Qwen3-0.6B/Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm / ggml-org/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_0.gguf): prefill …x, decode …x
LiteRT-LM / mlx-swift (litert-community/Qwen3-0.6B/Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm / Qwen/Qwen3-0.6B-MLX-4bit): prefill …x, decode …x
```

| Column | Meaning |
|---|---|
| Prefill tok/s | Prompt tokens read per second, the median of the starts |
| Decode tok/s | Answer tokens written per second, the median of the starts |
| Warm n, n | How many starts counted on a Mac, an iPhone or Windows. Older Mac and iPhone reports count runs |
| Decode spread %, Prefill spread % (Windows) | The fastest counted run minus the slowest, as a share of the median. On Windows: the fastest start minus the slowest. A wide spread means that they disagree: measure again |
| Text check | The text check looks for empty or broken replies, repetition and missing topic words. `unchecked`, or `no text` on Windows, stands on the benchmark task, which has no question to answer. A failed check leaves its task without an order. An answer marked for repetition or for going off the question keeps its speed without an order unless every runtime has the same mark. |
| Bits | The bits read from the file: body, output head, token embedding |
| Runs on (Windows) | The CPU with the engine's number of threads, or the GPU the engine named |
| Regime (phone) | `warm`: the engine had already run once in that process. `cold`: each run is a new process |
| CPU-capped runs (phone) | Runs during which the phone lowered its CPU clock |

On a Mac and an iPhone, each start runs the task four times. The first run never counts toward the speed.
The median of runs 2 to 4 gives one speed per start. The table shows the median of those speeds.
The report checks the actual start times before it names a faster engine. A missing or busy start leaves the
comparison without an order. The report identifies the start and exits with code 2. Run the comparison again
when the device is quiet. A `--quick` run or an older folder with one start per file says `too few starts`.

The lines under a table are ratios. 1.20x means LiteRT-LM was 1.2 times as fast as the other runtime. A Windows report has
sentences in their place. A line that starts with `Failed:` is a run that ended without a record, so its file was measured
with fewer runs. A Mac report ends with the engine versions that ran. When this checkout expects other versions, that line
names them too. A row of ExecuTorch or Core AI has a line of its own there: the version, whether it ran on the GPU or the
CPU, and what else is different from the other rows.

Under each ratio stand two lines, one for the prompt and one for the reply. Each says which runtime is faster, that the two are about
the same, or why these numbers do not decide it. Three examples: `reply: mlx-swift is faster (same bits)`,
`reply: about the same (within 5 %)` and `prompt: no order: one side has fewer than 3 counted passes`.
A ratio followed by `(≠ … / …)` compares two numbers that were not measured alike.

Where a runtime has a faster public form than the one that runs here, the plan and the report name it, with how much faster it was
where somebody measured it ([what the numbers mean](what-the-numbers-mean.md#before-you-call-one-faster)).

With three runtimes or more on one processor, two lines about all of them follow, for example `On the GPU, all 3 together:` and
`prompt: A is the fastest`. Between the CPU and the GPU nothing is said: a phone's table can have both.

- An engine is called the fastest only if it beats every other engine or shares first place with engines that beat all the rest.
  When only some engines can be compared, the report names the ones it leaves out.
- Two speeds can count as about the same when they are at most 5 % apart. On an Android phone the same run moves more, and it is 10 % on the
  CPU, and on the GPU and the NPU 20 % for the reply and 30 % for the prompt. These are the lines for `text` in
  [widths.tsv](../methodology/widths.tsv); a comparison runs no short chat.
- A ※ points to a note below. Beside a name it is about that number, beside `prompt` or `reply` it is about all of them, for example
  that they were not measured the same way.
- Where the first word of one runtime was not timed, its prompt speed is a range. It has an order only with a number that lies outside
  the whole range. If it has none with one of the others, none is called the fastest at the prompt.
- A number that is known to be wrong, or whose reply is no answer at all, is not compared.
  A broken reply takes away the order on its own task. The report names the file and task.
  If the clocks disagree, the report also leaves that engine and file out of the order on its other tasks.
  If the higher prompt speed on the long text did not bring the first words sooner, the pair has no prompt order
  on its own benchmarks either when those records lack a call time. The reply keeps its own order.
  A change in the speed of one prompt, which might have come from a cache, concerns only that task.

With the Mac and iPhone programs released up to 19 December 2026, LiteRT-LM's own benchmark loads the model again for every
run of the benchmark task, and the others do not. So against LiteRT-LM a faster runtime is named there only on a device where
one of its files was timed both ways, and only where the lead is larger than 1.5 times the largest difference that this made
([the rule](../methodology/fairness-rules.md#1611-how-our-tables-read-these-rules)); the words then say
"taken in unlike states". Everywhere else the task names none against it. On a Mac no runtime is
called faster for a model file of 12 GB or more either: it can heat the Mac enough to affect the comparison. LiteRT-LM is
set against each of the others, so a set without a file for it has speeds and no ratio.

Each file runs two tasks. `long-context-1024-gen256` reads a text that is 1,100 to 1,650 tokens long, depending on the
model. It writes up to 256 tokens, and the answer is checked. `native-benchmark-1024x256` is the engine's own benchmark
at exactly those counts. An Android phone runs the first task, and the second too for a model whose entry in the model
list has `native_rows`; ExecuTorch and Core AI run only the first. On Android every start of LiteRT-LM or llama.cpp answers the text twice, with a rest between,
and the second answer counts. On a Windows PC, it starts three times per task and runs four times in each start. Again
the first run is not counted.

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

- A failed text check on a counted pass leaves its task without an order. If all the file's replies fail, its row has no speed.
  Other tasks can still have an order. The comparison exits with 2 for a failed check on a counted pass.
- A benchmark run with other token counts than 1,024 and 256 gives its file no speed on that task.
- When the counted runs of a file read at speeds more than 5 % apart, the ratio line has no prefill ratio and says so.
- The command prints the table, says `Not all checks passed` and exits with 2 when a speed is missing or must not be used:
  a run did not finish, a reply is broken or off the question or could not be checked, the speed an engine reports does not
  fit the time its runs took, the computer was busy, or a phone was already hot when a counted run began.
- When the runs or starts of an engine lie more than 5 % apart, the command exits with 0, but that speed is marked
  `(rough)`, the last line names it, and how many times as fast an engine is, is said as a range. Run the command again
  when the computer is quiet.
- When every number may be used, the last line says `All checks passed`. On Linux it also says which engine is faster, or why
  neither is called so. With three runtimes or more it names the fastest of all. Where one of them has no order with the first
  ones, it says who is faster than whom, and who is left out. On a Windows PC that stands under each table.
- `--report` on the folder of a comparison ends with the same last line and the same exit code.
- On Windows, a start on a busy PC does not count, and a model file that changed during the comparison leaves no report.
- A phone session that did not pass its own start checks exits with 2, and its numbers are not a comparison.
