# edge-llm-bench

A neutral, reproducible benchmark harness for local LLM engines on real devices. It has stored runs for LiteRT-LM, llama.cpp, MLX (Swift package; on the Mac its Python package mlx-lm too), Apple Core AI, ExecuTorch and ONNX Runtime GenAI on a Mac Studio, iPhones, Android phones, a Windows laptop and the CPU of a Linux computer.

On Windows, use PowerShell. Type `.\bench.cmd` for `./bench` and `py -3` or `python` for `python3`, also in the lines that the commands print. [What a Windows PC needs, and its first five lines](docs/compare.md#on-a-windows-pc).

| Your question | What to type or open |
|---|---|
| Which runtime is fastest on my machine? | the six lines below, for one model, or [five lines on Windows](docs/compare.md#on-a-windows-pc). Other models and your own files: [docs/compare.md](docs/compare.md) |
| How many school maths questions does a file answer correctly? | [Count right answers](docs/right-answers.md) with `./bench answers` |
| Is LiteRT-LM faster than the best of the others, and where? | `./bench page --subject litert-lm` shows the [listed processors](methodology/first-screen.tsv) first, then the others by device, and ranks only comparable runs (one to eight minutes) |
| Can I look at your numbers in a browser, without measuring? | Yes: <https://john-rocky.github.io/edge-llm-bench/>, one table of speeds and the conditions of each number, with one button for colour. [How to build it yourself](next/README.md), also with runs of your own: that needs the raw records, about 1 GB more, and some minutes |
| Where are your newest numbers? Is the new release in them? | `./bench dashboard` writes `DASHBOARD.md`: a table for each Mac and phone, with the engine version and the day of every number |
| Is my model in the weekly run? If not, why? | `./bench track <model> --dry-run`, with the name it has on Hugging Face. It counts the runs that are stored and the rows that are planned |
| Which operation takes the time when a model is slow? | `./bench profile "<row>"` reruns an Android LiteRT-LM CPU or GPU row and shows time by operation. Read [a saved profile](results/raw/2026-09-11-catalog-x13-s26-android/profiles/PROFILE.md) offline. |
| Do my numbers agree with yours? | `./bench check-against mine.csv`, with your numbers in [these columns](docs/check-against.md) |
| Can this run every week, on phones in my own cloud project? | yes: write [two values](docs/cloud-week.md), the project and a bucket. A first run costs about 0.81 dollars, a week at most 36 (55 with a new LiteRT-LM release). `./bench cloud-week --first --dry-run` needs no account. With `--stand-in` in place of `--dry-run` you see a whole run, also without an account, with made-up numbers. You can also run [weekly on your own Mac](docs/weekly-on-your-mac.md). |
| Will I be told when a speed falls? | yes, by that weekly run: its job turns red, or your own command gets the text ([Every week](docs/cloud-week.md#every-week)) |
| Can my own Android phone measure by itself every week? | [Yes, over USB from a Mac or Linux computer](docs/weekly-on-your-phone.md), with no cloud account |
| Can it measure by itself, and how do I see that it ran? | Schedule a week on [your Mac](docs/weekly-on-your-mac.md) or [cloud phones](docs/cloud-week.md). The [nightly job](docs/OPERATIONS.md#runbook-the-dashboard-recurring-job-each-device-once-a-week-first-free-device-first) runs on the repository owner's computer. See [the log](https://github.com/john-rocky/edge-llm-bench/tree/heartbeat) and [GitHub's watch](https://github.com/john-rocky/edge-llm-bench/actions/workflows/still-measuring.yml). |

The page at the address above is built from `next/`. `./bench page` builds an earlier form of it. `page` and `dashboard` measure nothing: the first three of the six lines below are enough for them (on Windows the first three of its five). They say why a number is missing. `dashboard` shows each runtime with its own model file and settings.

In these two, green and bold mark the fastest number of the row and every number too close to it to call. How close depends on the machine and the task.
See the [table of widths](methodology/widths.tsv).

## Compare one model on your own machine

These lines measure Qwen3-0.6B with 4-bit weights in LiteRT-LM and llama.cpp, on a Mac in MLX (Swift package) too, and print the comparison. Nothing is built, and you do not need Xcode.

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/john-rocky/edge-llm-bench
cd edge-llm-bench
git sparse-checkout set --no-cone '/*' '!/results/raw/'
./bench setup
./bench compare Qwen/Qwen3-0.6B --set w4 --fetch
./bench compare Qwen/Qwen3-0.6B --set w4
```

| Your machine | The command | What it needs |
|---|---|---|
| Mac | the six lines above | Apple silicon, macOS 27 or newer |
| Linux | the six lines above; they measure its CPU | an x86-64 processor, Python 3.11 or newer, and the library libgomp (Ubuntu, Debian: `sudo apt install libgomp1`) |
| Windows | five lines for PowerShell or cmd: [docs/compare.md](docs/compare.md#on-a-windows-pc) | Windows 10 or 11, an Intel or AMD processor, Git, 64-bit Python 3.11 or newer |
| Android phone on a USB cable | `./bench setup android`, which prints the next line | a Mac with `adb` |

`setup` downloads the benchmark programs and checks them. `--fetch` downloads the model files to `~/.cache/huggingface`: 1.4 GB on a Mac, 0.8 GB on Linux and Windows. The last line estimates the time, measures and prints the report. Allow about 12 minutes on an M4 Max. Add `--quick` for about four minutes and speeds without a verdict. Close heavy programs before you start it. On Linux, each measurement first waits until the computer is quiet, for up to an hour. When others use the computer too, wait if their work may end within the hour: only a quiet run can name the faster engine. For rough numbers at once, end the wait with Ctrl-C and add `--now` to the last line: the report then marks them as no result. On Windows, a measurement on a busy PC does not count.

When a line cannot go on, it says what to do. If macOS offers to install its command line developer tools at the first line, accept, then start again: `git` and Python come with them.

`./bench compare --list` prints the models to choose from. [docs/compare.md](docs/compare.md) explains the report. [docs/what-the-numbers-mean.md](docs/what-the-numbers-mean.md) says what each number is, which runs count and which way is better.

To compare model files of your own, name one for each runtime: [docs/compare.md](docs/compare.md#files-of-your-own). To put a model on a list of your own and see its speeds in a browser table, use the commands of [next/ADDING.md](next/ADDING.md): they keep their runs in `mine/results`, and the table is built from there.

On a Mac, [`./bench helpers`](docs/helper-models.md) shows which models you can try with and without a helper that guesses the next tokens.

This clone leaves out the raw records, which take about 1 GB of disk space. `dashboard` writes the same table without them. `page` has every run too, and says below its first tables what is missing and which numbers differ from a full clone's. `git sparse-checkout disable` downloads them later. On Windows, run `git config core.longpaths true` in the clone before it, because some record files have long paths. To have everything from the start, use `git clone -c core.longpaths=true https://github.com/john-rocky/edge-llm-bench`.

## Compare on cloud phones, every week

`./bench cloud-week` measures LiteRT-LM and llama.cpp in turns on the same phones, on an iPhone MLX (Swift package) too, rented in your own Google Cloud project. Write two values, the project and a bucket, and start with one phone and one model.

Run these commands from the top of your clone.

```bash
export BENCH_CLOUD_PROJECT='my-project' BENCH_CLOUD_BUCKET='my-bucket'
./bench cloud-week --first
```

This first run costs about 0.81 dollars. An ordinary week measures six models on a Galaxy S26 and four each on an iPhone 16 Pro and a Pixel 9. The estimate is about 33 dollars. The week costs at most 36 dollars.

A new LiteRT-LM release is measured beside the old one for two weeks, or for up to four when the two could not be compared, and each of these weeks costs at most 55. The same rule applies to llama.cpp. The weekly estimates are 50.07 dollars for LiteRT-LM and 48.84 for llama.cpp. [The weekly guide](docs/cloud-week.md) explains how to set other limits and run the measurements automatically.

## Check an engine release

Use the harness to check whether a new engine release changed speed on your devices, or to measure a model and keep every raw log.

This repo publishes no rankings between runtimes. The raw records are here, so you can build a leaderboard yourself with no device. With or without the raw records, this writes `LEADERBOARD.md`, which git ignores:

```bash
python3 scripts/build_summary.py && python3 scripts/render_leaderboard.py
```

## Check your own numbers, and find why a row is slow

`./bench check-against their.csv` puts a sheet of your own numbers beside the ones stored here. It says which agree, and for the others the first condition that differs ([docs/check-against.md](docs/check-against.md)).

`./bench profile "<row>"` runs one row again with a profiler, on an Android phone or on a Linux computer, and writes one page that says where the time went. A row is a record file, or its device, engine, model and task. On an Android phone and on Linux, the report of `./bench compare` has this command, filled in, where LiteRT-LM is behind. An Android row needs a phone on a USB cable, or `--ddp` for a phone of a device lab, which is billed to your Cloud project. [docs/profiling-subcommand-design.md](docs/profiling-subcommand-design.md) explains how to read a local profile.

`./bench memory <record>` says where one stored run's memory goes: the load, the prompt or the reply ([docs/memory-of-one-run.md](docs/memory-of-one-run.md)).

`./bench page` builds the earlier form of the browser table. For a new page, use [next/README.md](next/README.md). The earlier one shows the newest numbers, their history and what changed in one HTML file, starting with the GPUs of the Mac Studio (M5 Max), Galaxy S26 and iPhone 18 Pro. It takes a few minutes (eight on a Windows laptop) and writes `.dashboard/history/index.html`, about 16 MB. Open that file in a browser. On a computer without a screen, copy it to your own first. `./bench digest --print` shows what changed in at most five lines, and the commands that look into it: [from a lower number to the commits behind it](docs/from-a-change-to-its-commits.md). `--results <folder>` reads a results folder of your own ([what they write](docs/cloud-week.md#where-the-results-are)).

## Setup

You can read the records without any setup. To measure, set up the device once. `./bench doctor` says what is missing and how to fix it.

| Device | Setup | First time | Guide |
|---|---|---|---|
| Mac | `./bench setup` | under a minute | [docs/setup.md](docs/setup.md) |
| Android phone on a USB cable | `./bench setup android` | – | [docs/setup.md](docs/setup.md#android) |
| iPhone | build and sign an app in Xcode | half a day | [`docs/OPERATIONS.md`](docs/OPERATIONS.md) |
| Linux x86-64, on its CPU | `./bench setup` | under a minute | [docs/compare.md](docs/compare.md#on-linux-x86-64-cpu) |
| Windows PC | `.\bench.cmd setup windows` | about a minute | [docs/compare.md](docs/compare.md#on-a-windows-pc) |
| Windows, over SSH | build LiteRT-LM on the laptop | about an hour | [`windows/README.md`](windows/README.md) |

Only people who change the Mac program build it: about 45 minutes the first time ([docs/setup.md](docs/setup.md#build-the-program-yourself)).

## Measure a new release

A `.cells` file lists what to measure. Each line, called a cell, names a platform, an engine, a model and a task.

```bash
./bench release-watch        # upstream releases vs environment.lock.json (needs gh, signed in)
./bench matrix  matrices/apple-warm-matrix.cells    # on a Mac with an iPhone
./bench regress matrices/release-regression-litert.cells \
    --engine litert-lm --baseline engine:v0.18.0
```

`regress` measures the list, then prints what changed against the version you name. It follows the same rule as `./bench digest`
and uses the same words. A number of another day is called lower or higher once two nights of each version say so. A version is called slower or faster only where both
ran in one session, which [`./bench cloud-week`](docs/cloud-week.md) does for each new LiteRT-LM release. Exit code 10 means that a
number changed. 1 means that the new version crashed, failed the text check or gave no number in a row that was not skipped; the text
names the rows. 0 means that no change is certain, not that all is well: the text says what is not decided yet and what could not be
compared.

The `matrix` line measures on an iPhone, the `regress` line on a Mac, an iPhone and an Android phone on a USB cable. Set them up
first (above). `--platform android` takes only the Android lines; `mac` and `iphone` work the same way. Many lines of the
iPhone list need model files that are put on the phone by hand. `litert-community/Gemma3-1B-IT` is one of them: accept its
terms on Hugging Face and download the file yourself, since the app has no token.

In these lists a model is one line. For example, this one measures LFM2.5-1.2B on an Android phone's GPU:

```
android litert-lm litert-community/LFM2.5-1.2B-Instruct short-chat backend=gpu file=LFM2.5-1.2B-Instruct_int4_gpu.litertlm
```

Every run writes a JSON record and its raw console log under `results/raw/<campaign>/`. The operating manual is [`docs/OPERATIONS.md`](docs/OPERATIONS.md), and [`skills/`](skills/) has playbooks for coding agents.

## Quickstart for Android on the Developer Device Platform

If you have no phone of your own, this route runs the Android cells on a phone in Google's Developer Device Platform (DDP), with no adb. You need gcloud signed in, a Cloud project with the Device Run API enabled, a bucket in it you can read and write, and python3 >= 3.10 with `huggingface_hub`.

```bash
git clone https://github.com/john-rocky/edge-llm-bench && cd edge-llm-bench
TAG=$(python3 -c 'import json; print(json.load(open("android/engine-pins.json"))["android_pins"]["litert-lm"])')
mkdir -p android/bin
curl -fL https://github.com/john-rocky/edge-llm-bench/releases/download/android-litert-lm-$TAG/litert-lm-$TAG-android-arm64.tar.gz \
  | tar xz -C android/bin && mv android/bin/litert-lm-$TAG-android-arm64 android/bin/$TAG
./bench doctor --platform ddp
./android/ddp/selftest.py
```

`selftest.py` runs offline and costs nothing. The next command is billed to your project. It starts one job with two runs on `akita-35`, a Pixel 8a.

```bash
./bench matrix matrices/ddp-first-run.cells --ddp akita-35 \
    --project <your project> --bucket gs://<your bucket>
```

The records land in `results/raw/<date>-ddp-akita-35-android/app-path-android/*.json`.

### Run the Android cells on a Developer Device Platform phone

The [full steps](docs/ddp-phone.md) include a dry run and what it costs.

## How the numbers are checked

- Every row names its quantization recipe and engine version.
- The text check looks for empty or broken replies, repetition and missing topic words. It cannot tell whether a reply is correct.
- Trials that disagree too much give no verdict.
- A crash, an out-of-memory run or an unsupported configuration stays in the table with its reason.
- Device performance can drift between sets of runs. Each set starts with a reference benchmark. The harness uses changes in the reference to adjust comparisons between sets.
- Two runs with different token budgets or modes are not scored against each other.

See the [full rules](methodology/fairness-rules.md) and [how records are kept](docs/background.md).

## Coverage

[The table of devices](results/summary/README.md#which-runtime-is-measured-on-which-device) shows which engine is measured on which device, on which processors and with how many models. The table is made from the stored runs. `results/summary/device-runs.csv` has every one of them.

Pixel phones can be measured with the same commands. Results from them are not published here.

## Endurance

`endurance-chat-30m` holds one conversation in one engine process for 30 minutes and records every turn: decoding speed, how much of the key-value (KV) cache is in use, memory usage and thermal state. It runs with LiteRT-LM only ([protocol](methodology/endurance.md), [devices with stored runs](results/summary/README.md#other-tasks)).

## Provenance

This harness was carved out of [apple-silicon-llm-bench](https://github.com/john-rocky/apple-silicon-llm-bench), which remains the archive of published tables and raw history back to 2026-05.

License: MIT.
