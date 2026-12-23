# edge-llm-bench

A neutral, reproducible benchmark harness for local LLM engines on real devices. It has stored runs for LiteRT-LM, llama.cpp, MLX, Apple Core AI, ExecuTorch and ONNX Runtime GenAI on a Mac Studio, iPhones, Android phones and a Windows laptop.

## Compare one model on your Mac

These lines measure Qwen3-0.6B with 4-bit weights in LiteRT-LM, llama.cpp and MLX, and print the comparison. You need a Mac with Apple silicon and macOS 27 or newer. Nothing is built, and you do not need Xcode.

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/john-rocky/edge-llm-bench
cd edge-llm-bench
git sparse-checkout set --no-cone '/*' '!/results/raw/'
./bench setup mac
./bench compare Qwen/Qwen3-0.6B --set w4 --fetch
./bench compare Qwen/Qwen3-0.6B --set w4
```

`setup` downloads the benchmark program and checks it. `--fetch` downloads 1.4 GB of model files to `~/.cache/huggingface`. The last line says how many minutes it can take, then measures and prints the report. Close heavy programs before you start it. All six lines together took `<measured>` minutes on a Mac Studio (M4 Max).

A line that cannot go on ends with one line that says what to do. If macOS offers to install its command line developer tools at the first line, accept, then start again: `git` and Python come with them.

[docs/compare.md](docs/compare.md) explains the report and compares other models, your own files, and models on Linux or a phone.

This clone leaves out the raw records, which take about 1 GB of disk space. `git sparse-checkout disable` downloads them later. To have everything from the start, use `git clone https://github.com/john-rocky/edge-llm-bench`.

## Check an engine release

![Bar chart of LiteRT-LM v0.16.0 against the previous run of each measurement on a Mac Studio, a Pixel 8a and an iPhone 17 Pro. Decode on Qwen3-0.6B improved 14.2 % on the Mac, and the other five measurements moved less than 1 %.](docs/charts/v0160_regression_verdicts.png)

Use the harness to check whether a new engine release changed speed on your devices, or to measure a model and keep every raw log. The chart shows that check for LiteRT-LM v0.16.0: each bar compares one measurement with its previous run.

This repo publishes no rankings between runtimes. Every raw record is here, so you can build a leaderboard yourself with no device. In either clone, this writes `LEADERBOARD.md`, which git ignores:

```bash
python3 scripts/build_summary.py && python3 scripts/render_leaderboard.py
```

## Setup

You can read the records without any setup. To measure, set up the device once. `./bench doctor` says what is missing and how to fix it.

| Device | Setup | First time | Guide |
|---|---|---|---|
| Mac | `./bench setup mac` | under a minute | [docs/setup.md](docs/setup.md) |
| Android phone on a USB cable | `./bench setup android` | `<measured>` | [docs/setup.md](docs/setup.md#android) |
| iPhone | build and sign an app in Xcode | half a day | [`docs/OPERATIONS.md`](docs/OPERATIONS.md) |
| Linux x86-64, on its CPU | nothing: `./bench compare` downloads the engines | – | [docs/compare.md](docs/compare.md#on-linux-x86-64-cpu) |
| Windows, over SSH | build LiteRT-LM on the laptop | about an hour | [`windows/README.md`](windows/README.md) |

Only people who change the Mac program build it: about 45 minutes the first time ([docs/setup.md](docs/setup.md#build-the-program-yourself)).

## Measure a new release

A `.cells` file lists what to measure. Each line, called a cell, names a platform, an engine, a model and a task.

```bash
./bench release-watch        # upstream releases vs environment.lock.json
./bench matrix  matrices/apple-warm-matrix.cells
./bench regress matrices/release-regression-litert.cells \
    --engine litert-lm --version v0.16.0 --baseline engine:v0.15.0
```

Adding a model takes one more line. For example, this one measures LFM2.5-1.2B on an Android phone's GPU:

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

`selftest.py` runs offline and costs nothing. The next command is billed to your project. It runs one job twice on `akita-35`, a Pixel 8a, and took 7 minutes on 2026-10-16:

```bash
./bench matrix matrices/ddp-first-run.cells --ddp akita-35 \
    --project <your project> --bucket gs://<your bucket>
```

The records land in `results/raw/<date>-ddp-akita-35-android/app-path-android/*.json`.

### Run the Android cells on a Developer Device Platform phone

The [full steps](docs/ddp-phone.md) include a dry run and what it costs.

## How the numbers are checked

- Every row names its quantization recipe and engine version.
- Trials that disagree too much come back UNRELIABLE instead of scored.
- A crash, an out-of-memory run or an unsupported configuration stays in the table with its reason.
- Device performance can drift between sets of runs. Each set starts with a reference benchmark. The harness uses changes in the reference to adjust comparisons between sets.
- Two runs with different token budgets or modes are not scored against each other.

See the [full rules](methodology/fairness-rules.md) and [how records are kept](docs/background.md).

## Coverage

[docs/coverage.md](docs/coverage.md) lists which engine has been measured on which device, and why the others haven't. `results/summary/device-runs.csv` has every stored run.

## Endurance

`endurance-chat-30m` holds one conversation in one engine process for 30 minutes and records every turn: decoding speed, how much of the key-value (KV) cache is in use, memory usage and thermal state. It runs on a Mac and a Galaxy S26, with LiteRT-LM only for now ([protocol](methodology/endurance.md)).

## Provenance

This harness was carved out of [apple-silicon-llm-bench](https://github.com/john-rocky/apple-silicon-llm-bench), which remains the archive of published tables and raw history back to 2026-05.

License: MIT.
