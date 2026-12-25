# First-time setup

Reading needs no setup: the records and the regression verdicts are in the repository, and the leaderboard renders from
them (the [README](../README.md) has the command). To measure, set up the device once. This says what is missing, with
the command that fixes it:

```bash
./bench doctor
```

`bench` needs Python 3.9 or newer, and 3.11 on Windows. macOS brings one with its command line developer tools, as
`/usr/bin/python3`.

## Mac

You need Apple silicon and macOS 27 or newer. The published program has LiteRT-LM, llama.cpp, MLX (Swift package) and
Core AI in it, so you need no Xcode, no Homebrew and no build:

```bash
./bench setup
```

It downloads the program for the LiteRT-LM version this checkout pins, checks its size and SHA-256, unpacks it into
`.build/downloaded/`, and starts it once. On a Mac Studio this took 17 seconds, with a 71 MB download. If no program is
published for that version yet, it takes the newest older one and says so. A second call checks the files and downloads
nothing.

The first comparison is then two lines ([compare.md](compare.md)):

```bash
./bench compare Qwen/Qwen3-0.6B --set w4 --fetch
./bench compare Qwen/Qwen3-0.6B --set w4
```

### Which program runs

`compare`, `matrix` and `doctor` use the first of these that is there:

1. the program `$YS_BIN` names
2. this checkout's own build, in `.build/dd-mac/`
3. the program from `./bench setup mac`

Every record names the engine versions of the program that ran, read from the `engine-pins.json` beside it. They can
differ from the versions this checkout pins, for example after a `git pull`. `doctor` and the report then say so in one
line. Run `./bench setup mac` again to get the newer program if there is one.

`./bench setup mac --beside b13400` gets a second program that holds that release of LiteRT-LM or llama.cpp. Only the cells
lines with `beside=b13400` run it, next to the program above
([dashboard-cells-v1.md](dashboard-cells-v1.md), "Two Mac programs in one session"). A second program with another MLX Swift,
or with a llama.cpp that no published program holds, is built on the Mac: `python3 scripts/build_mac_beside.py 0.33.1
--register` (or `b13642`), after `scripts/build_yardstick_mac.sh`.

`scripts/build_yardstick_mac.sh` writes that file with every build. A build without it takes the versions of the checkout
it lies in (`ios/BenchmarkApp/Vendored/engine-pins.json`). The records of a build outside any checkout name no version,
and one line says so.

### Build the program yourself

Only people who change the Mac program or its engines need this. The first time takes about 45 minutes: 37 for the
engines and 4 for the program on a busy Mac Studio ([the log](first-run-rehearsal-2026-08-26.md)). You need Xcode and
XcodeGen.

```bash
brew install xcodegen
ios/BenchmarkApp/scripts/bootstrap.sh
scripts/build_yardstick_mac.sh
./bench doctor --platform mac
```

`bootstrap.sh` gets the engines. `build_yardstick_mac.sh` builds the program. From then on this
checkout runs your build. When the benchmark's own code has changed since, `./bench doctor --platform mac` says so: build it
again. To go back to the published program, delete `.build/dd-mac`.

## Android

You need `adb` from Android's
[platform-tools](https://developer.android.com/tools/releases/platform-tools), and a phone on a USB cable with USB
debugging switched on. The engines are published too, so you need no NDK and no build:

```bash
./bench setup android
```

It downloads LiteRT-LM (one build for the CPU, one for the GPU) and llama.cpp, checks them, and copies them to
`/data/local/tmp/llmbench` on the phone. With several phones attached it lists them; pick one with `--serial`. If
another build is already on the phone, it changes nothing and says which one. `--replace` puts the pinned build there and
deletes the caches the old one left. The Galaxy S26, Pixel 8a and Pixel 11 Pro also get llama.cpp's file for Snapdragon
phones, which their CPU rows run (`android/phone-settings.json`).

The model downloads need one Python package:

```bash
python3 -m venv ~/elb-venv
. ~/elb-venv/bin/activate
pip install huggingface_hub
```

[compare.md](compare.md#on-a-phone) has the first comparison on a phone. [`android/README.md`](../android/README.md) has
the engine builds and the other engines.

## iPhone

This is the long one. You build and install BenchmarkApp, which needs Xcode signing and two increased-memory
entitlements that only Xcode's window can set. Plan half a day the first time.
[OPERATIONS.md](OPERATIONS.md) has the steps.

## Windows

To measure the PC you sit at, nothing is built:

```
.\bench.cmd setup windows
```

It downloads LiteRT-LM's Python package and the llama.cpp programs, checks their size and SHA-256, and unpacks them into
`.build\downloaded\windows` in the checkout. On a PC with an NVIDIA GPU it also gets llama.cpp's CUDA build. It installs
nothing into Windows. A second call checks the files and downloads nothing.
[compare.md](compare.md#on-a-windows-pc) says what the PC needs and has the first comparison.

### Over SSH

The rows of a `.cells` file run on a laptop you drive over SSH from another machine. They use LiteRT-LM's command line
program. It is not published for Windows, so it is built on the laptop, about 50 minutes with 16 cores. llama.cpp comes
from its published release. [`windows/README.md`](../windows/README.md) has the steps.

## What the harness checks while it measures

On the Mac and the iPhone, a run that starts hot, whose trials spread widely, or that records no decoding is set aside
and repeated once (`scripts/cell_gate.py`). Both attempts count, except one that began at the heat state "serious" or worse when the
other did not. What still fails is marked ⚠ in the leaderboard and the charts.

On Android, a run waits until the phone reports its normal temperature, and only one benchmark at a time can use a phone
([methodology](../methodology/android.md)). The engine starts on the cores that this bench uses on that phone, and each launch
prints that choice. A phone that the bench has not measured gets no core mask. `BENCH_CPU_MASK=f0` sets one and `BENCH_CPU_MASK=` none;
the wrong one can cost most of the speed ([an example](../devices/galaxy-s26.md)).
