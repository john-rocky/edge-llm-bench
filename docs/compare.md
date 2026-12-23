# Compare one model across runtimes

`./bench compare` measures one model's LiteRT-LM, llama.cpp and MLX files that store the weights at the same number of
bits, in one session on one Mac or phone.

## On a Mac

You need a Mac with Apple silicon and macOS 27 or newer, and the benchmark program: `./bench setup mac` downloads it
([setup.md](setup.md#mac)). A model file may take up to 60 % of the Mac's memory; a larger one is refused with both sizes.

```bash
./bench compare Qwen/Qwen3-0.6B --set w4 --dry-run
./bench compare Qwen/Qwen3-0.6B --set w4 --fetch
./bench compare Qwen/Qwen3-0.6B --set w4
```

`--dry-run` prints the files, the runs and the command, and measures nothing. `--fetch` downloads the model files that
are missing to `~/.cache/huggingface`. The last command says how many minutes it can take, checks the plan, runs every
file, and prints the report. Close heavy programs before you start it. If a step fails, the command stops with that
step's exit code.

`--set` names the bits: `w4`, `w8` (the default), `w4e8` or `w4h8` ([model-list.md](model-list.md) has the table).
`--file llama.cpp=/path/to/model.gguf` measures a file of your own in place of the listed one.

A run links the model files, also across volumes, and never copies them. The links are removed when it ends. On a Mac,
LiteRT-LM also writes caches while it runs, about as large as its file. `--dry-run` and `--fetch` say how much space to
expect.

The records are in `results/raw/<date>-compare-<model>-<set>-<id>-mac/`. To print the report again:

```bash
./bench compare --report results/raw/<date>-compare-<model>-<set>-<id>-mac
```

## On a phone

The phone is attached to a Mac. These phones have rows. A phone with another model number is refused before anything runs
on it:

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

The phone run starts in the background. The command prints its process id, its log file, and the `--report` command for
the end. MLX does not run on Android, so an Android report has LiteRT-LM and llama.cpp only.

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
| Text check | How many answers failed the check for empty, repeating or off-topic text. `unchecked` stands on the benchmark task, which writes no answer |
| Bits | The bits read from the file: body, output head, token embedding |
| Regime (phone) | `warm`: the engine had already run once in that process. `cold`: each run is a new process |
| CPU-capped runs (phone) | Runs during which the phone lowered its CPU clock |

The lines under a table are ratios: 1.20x means LiteRT-LM was 1.2 times as fast as the other runtime. A line that
starts with `Failed:` is a run that ended without a record, so its file was measured with fewer runs. A Mac report ends
with the engine versions that ran. When this checkout pins other versions, that line names them too.

Each file runs two tasks. `long-context-1024-gen256` reads a text that is 1,100 to 1,650 tokens long, depending on the
model. It writes up to 256 tokens, and the answer is checked. `native-benchmark-1024x256` is the engine's own benchmark
at exactly those counts. An Android phone runs only the first task. On a Mac, each file runs four times per task, and
the first, cold run is not counted.

Compare numbers inside one report only. The same device can differ by 16 to 25 % between two sessions.

## What it refuses

Before it measures:

- Fewer than two runtimes have a file at these bits. There is nothing to compare.
- A `--file` stores other bits than `--set` names. The bits are read from the file, not from its name.
- A model file is missing. The message has the `--fetch` command to run.
- The Hugging Face Hub has no model of that name, or the model is gated.
- A file is larger than 60 % of the Mac's memory, or an Android phone has no line in the size table.
- The Mac's disk would have less than 5 GB left beside LiteRT-LM's caches.
- The phone is busy, or an engine is not on it. The message or the log file names what is missing.

In the report:

- A file whose answers all failed the text check gets no speed and no ratio, on the benchmark task too. The table gives
  the reason. A fast wrong answer is not a result.
- A benchmark run with other token counts than 1,024 and 256 gives its file no speed on that task.
- When a file has no speed on a task, the command prints the table and exits with 2.
- A phone session that did not pass its own start checks exits with 2, and its numbers are not a comparison.
