# Android benchmarks — adb-driven CLI benchmarks (Pixel 8a first)

Engines with Android support: **LiteRT-LM** (cpu/gpu; on the Galaxy S26 also npu,
from this repo's own runtime build) and **llama.cpp** (cpu; on Snapdragon phones also
npu and gpu, from the release's official Snapdragon asset) — "Side builds" below —
and **ONNX Runtime GenAI** (cpu, the official release AAR — "ONNX Runtime GenAI"
below). MLX and Core AI are Apple-only (n/a rows); Cactus is a phase-2 slot.
How the harness measures Android runs and how they differ from benchmarks on Apple devices:
`methodology/android.md`. Device notes: `devices/pixel-8a.md`.

## The short way: published engines

With `adb` installed and one phone attached, this downloads the pinned LiteRT-LM (the CPU and the GPU build) and
llama.cpp, checks them and puts them on the phone. It needs no bazel and no NDK:

```bash
./bench setup android
```

`--serial <serial>` picks one of several phones. A build on the phone that is not the pin stays as it is until you add
`--replace`. [docs/setup.md](../docs/setup.md#android) says more. The rest of this page is for building the engines, for
the other engines, and for what the short way does step by step.

## Prerequisites for a build (one-time, host Mac)

- `adb` (Android platform-tools), device with USB debugging authorized
- `bazelisk` (`brew install bazelisk`) — respects the checkout's `.bazelversion`
- Android NDK r28b+ (Android Studio SDK manager); auto-detected under
  `~/Library/Android/sdk/ndk`, or set `ANDROID_NDK_HOME`
- `python3 -m pip install huggingface_hub` (model downloads; for a gated repo, accept its terms on the model page, then
  `hf auth login`)

## Engine acquisition

The published binaries by hand, without a phone attached (prebuilt at the pinned tag, hashes match
the lockfile; `./bench setup android` does this and the push below):

```bash
TAG=$(python3 -c 'import json; print(json.load(open("android/engine-pins.json"))["android_pins"]["litert-lm"])')
mkdir -p android/bin
curl -fL https://github.com/john-rocky/edge-llm-bench/releases/download/android-litert-lm-$TAG/litert-lm-$TAG-android-arm64.tar.gz \
  | tar xz -C android/bin && mv android/bin/litert-lm-$TAG-android-arm64 android/bin/$TAG
android/scripts/fetch_llama_android.sh                         # the pinned release's official android tar
```

Another release: `TAG=v0.19.0` in place of the first line, and `LLAMA_TAG=b11721` before the script.
`./bench profile` prints the finished line for the build a row needs.

Per-release source build (what produced that archive; needed for tags with no
release asset):

```bash
LITERTLM_TAG=v0.17.0 android/scripts/build_litert_lm_main.sh   # bazel source build, 10-20 min first time
```

- LiteRT-LM releases ship **no Android binary** (verified v0.14–v0.17: v0.17.0's assets are two xcframeworks +
  `litert_lm_main.macos_arm64`, checked 2026-09-14), so this
  is a per-release source build into `android/bin/<tag>/` (binary + GPU `.so`
  set). On a macOS host the build needs `--enable_platform_specific_config`
  (encoded in the script; upstream google-ai-edge/LiteRT-LM#3247).
- llama.cpp ships an official `android-arm64` artifact at the same tag
  the Apple arm pins (since 2026-10-19; `b8999` before) — no build (official-sdk rule). CPU-only.
- Both record sha256 pins in `android/engine-pins.json`; every result row
  carries `engineVersion`/`engineArtifact` from there.

### Build from head or a PR

`LITERTLM_REF` builds a git ref instead of a tag: a commit sha (7 to 40 hex
digits), a branch, or a pull request's head (`pr/<N>`). Its label names the
output directory and the pins entry: `main-<sha9>` for a sha or the branch
`main`, `<branch>-<sha9>` for another branch (`/` written as `-`),
`pr<N>-<sha9>` for a pull request, where `<sha9>` is the first 9 hex digits of
the commit `git ls-remote` resolves.

```bash
LITERTLM_REF=main android/scripts/build_litert_lm_main.sh       # -> android/bin/main-<sha9>/
LITERTLM_REF=<sha> android/scripts/build_litert_lm_main.sh      # -> android/bin/main-<sha9>/
LITERTLM_REF=pr/<N> android/scripts/build_litert_lm_main.sh     # -> android/bin/pr<N>-<sha9>/
LITERTLM_REF=pr/<N> LITERTLM_DRY_RUN=1 android/scripts/build_litert_lm_main.sh   # label, commit, every command; runs none
```

The script fetches that one commit (`git init`, `git fetch --depth 1`,
`git checkout FETCH_HEAD`; git-lfs brings the `.so` files) into
`~/.cache/apple-silicon-llm-bench/litert-lm-<label>`, runs the same bazel
build as for a tag, and writes `android/bin/<label>/`: both tools, the GPU
`.so` set, `SHA256SUMS` and `BUILD_INFO` (the requested ref, the commit, its
date and subject, `git describe`, the NDK and bazel versions, the build time
and host; no home path). It then writes the entry `litert-lm.<label>` into
`android/engine-pins.json` with `android/scripts/pins_add.py`;
`android_pins` is not changed.

A DDP run takes that build by its label (without the flag it runs
`android_pins`' tag):

```bash
BENCH_ANDROID_BIN_DIR=android/bin ./bench matrix <cells> --ddp <id> --engine-build <label> \
    --dry-run --project <p> --bucket gs://<b>        # then the same without --dry-run
```

Every job then pushes the files of `<dir>/<label>/`, each checked against the
entry first, its labels carry `engine=<label>`, and the records' witness
stamps `engineVersion` `<label>`.

An engine built elsewhere (another machine, a change that is not on GitHub):
put its files, `litert_lm_main`, `litert_lm_advanced_main` and the tag's `.so`
set (7 files at v0.19.0, 9 at v0.18.0), flat in `<dir>/<label>/`, then

```bash
android/scripts/pins_add.py <label> <dir>/<label>    # --dry-run prints the entry and writes nothing
BENCH_ANDROID_BIN_DIR=<dir> ./bench matrix <cells> --ddp <id> --engine-build <label> \
    --project <p> --bucket gs://<b>
```

`pins_add.py` refuses (exit 2, nothing written) a directory without both
tools or without a `.so` file, a git-lfs pointer file in place of a binary,
and a label the file already holds (`--replace` writes it again). Beside a
tool's sha256 it writes the build number of the NDK the tool was built with
(`litert_lm_main_ndk_build`), which stands in the program's own Android note; a
program without one is entered without it, and a line says so. The
check before running benchmarks on an attached phone refuses a build that is not
`android_pins`' tag: a non-pin build on an attached phone is pushed by hand
into the flat dir and put back ("Push runtime to the device" below).

## Push runtime to the device

LiteRT-LM (the tag in `android/engine-pins.json` `android_pins`, v0.21.0 since 2026-12-19):

```bash
android/scripts/deploy_litert_lm_android.sh v0.21.0 <serial> --reset-caches
```

It pushes `litert_lm_main`, `litert_lm_advanced_main` and the tag's `.so` files (one at v0.21.0, five at v0.19.0) to the flat
`/data/local/tmp/llmbench/`, compares the phone's sha256 of all of them with the tag's pin (exit 1 on
any mismatch: the witness reads the tools' sha only, so a stale `.so` would otherwise go unseen),
and with `--reset-caches` deletes every LiteRT-LM bundle's engine caches and firstEver markers on
the phone (the same paths the dashboard job's storage rotation deletes; models and records stay).
`--check` compares without pushing.

A phone of the recurring job gets the pinned LiteRT-LM and llama.cpp from its evening step when it still has
exactly the ones that were pinned before (`docs/dashboard-recurring-job-v1.md` section 13). The files here are for
every other phone.

llama.cpp (the tag in `android/engine-pins.json` `android_pins`; a folder that is not in `android/bin/` comes with
`LLAMA_TAG=$T android/scripts/fetch_llama_android.sh`):

```bash
T=$(python3 -c 'import json; print(json.load(open("android/engine-pins.json"))["android_pins"]["llama.cpp"])') S=<serial>
adb -s $S shell mkdir -p /data/local/tmp/llmbench
adb -s $S push android/bin/llama-$T/llama-server android/bin/llama-$T/llama-cli android/bin/llama-$T/llama-bench /data/local/tmp/llmbench/
adb -s $S push android/bin/llama-$T/*.so /data/local/tmp/llmbench/    # every lib: the engine
adb -s $S shell 'cd /data/local/tmp/llmbench && chmod +x llama-server llama-cli llama-bench'
python3 -c 'import sys; sys.path.insert(0, "android/bench"); import run_cell as r
for t in ("llama-server", "llama-cli", "llama-bench"): print(t, r.observed_engine(t, r.load_pins(), sys.argv[1])[0])' $S
```

`llama-server` runs the text tasks (`android/bench/llama_two_pass.sh`, which the runner pushes itself with the request).
Push every `.so`: from b10903 on the three tools are 7 KB launchers that load the engine
from the libraries beside them, and b11721's launchers are byte-identical to b10903's.
The last line is the witness a cell stamps (`run_cell.observed_engine`): it hashes the
tools and every lib of the pin's `so_files` (the tools' DT_NEEDED libraries and the CPU
backend variants) on the phone and must print the tag for both tools; a lib left from
another build prints `unknown (… with lib <name> …)`.

Models are HF-downloaded on the host and pushed on first use by the driver.

## Developer Device Platform phones (`android/ddp/`, no adb)

`./bench matrix <cells> --ddp <device id> --project <p> --bucket gs://<b>` runs
the file's rows whose engine build is on this host (`BENCH_DDP_ALL_RUNTIMES=0`: only
the LiteRT-LM rows of the flat build above) on a Developer Device Platform phone instead of an attached one: `android/ddp/run_ddp.py`
uploads the same engine files (from `android/bin/<tag>/` or
`$BENCH_ANDROID_BIN_DIR/<tag>/`, each checked against `android/engine-pins.json`),
the model and the prompt to the bucket, and submits Device Run sessions whose job
binary is the wrapper `android/ddp/ddp_cell.sh`, which runs `run_cell.py`'s
on-device sampler shell on the unit; `android/ddp/record.py` turns the pulled
output into the same schema-v1 records. The engine files come from the release
`android-litert-lm-<tag>` ("Engine acquisition" above; the release for the pinned
tag is published with the pin bump) or the source build. Verify the path with
no network and no billing: `android/ddp/selftest.py`, with the pinned engine
files in place (a fake gcloud, a temp dir as the bucket, a fake Device Run
server). Setup on a fresh machine: the README section "Run the Android cells on
a Developer Device Platform phone"; details: `docs/ddp-integration.md`;
runbook: `docs/OPERATIONS.md` "Run cells on DDP".

## Side builds (llama.cpp on the NPU and the Adreno GPU, LiteRT-LM on the NPU)

The `llama.cpp-npu` / `llama.cpp-gpu` rows (cells `backend=npu|gpu
engine-build=<tag>`) run llama.cpp's official Snapdragon release asset from a
directory of its own on the phone, `/data/local/tmp/llmbench/engines/<tag>/{bin,lib}`
— never the flat directory above, where the pinned CPU build's libraries carry
the same names. `<tag>` is the build's key in `android/engine-pins.json`. The
dashboard job's evening step puts the builds a weekly list names on the phone
(`docs/dashboard-recurring-job-v1.md` §13); the commands below are for a phone
outside the job, and for a build the step's log names as one it cannot send. A
build whose folder on the phone lacks a tool (`llama-server`, in a folder laid
before the text rows ran in it) gets the missing files from that step too.

```bash
# Use the row's engine-build=<tag>-snapdragon. The weekly S26 lists use b13368 and b13642.
# This example uses b11469.
LLAMA_FLAVOR=snapdragon LLAMA_TAG=b11469 android/scripts/fetch_llama_android.sh
#   -> android/bin/llama-b11469-snapdragon/{bin,lib}, pin "b11469-snapdragon"
E=/data/local/tmp/llmbench/engines/b11469-snapdragon
adb shell mkdir -p $E/bin $E/lib
(cd android/bin/llama-b11469-snapdragon/bin && adb push llama-server llama-cli llama-bench $E/bin/)
adb push android/bin/llama-b11469-snapdragon/lib/*.so $E/lib/
adb shell chmod +x $E/bin/llama-server $E/bin/llama-cli $E/bin/llama-bench
```

Push every `.so`: the 7 KB launchers load the engine from `lib/` with no
RUNPATH (`llama-cli` alone needs eleven of them, `libllama-server-impl.so` and
`libmtmd.so` among them), and the runner sets `LD_LIBRARY_PATH` and
`ADSP_LIBRARY_PATH` to `$E/lib`. The OpenCL program cache goes to `$E/clcache`
on the first GPU chat launch, which the runner labels `firstEver`; pushing the
build again into an emptied directory relabels the next one. The witness reads
`$E/bin/<tool>` and the pinned libs in `$E/lib/` (a lib that is not the pin's
stamps `unknown`), and a cell whose `engines/<tag>` is not on the phone stops
before any launch. Settings, device lines and disclosures:
`docs/dashboard-cells-v1.md` "NPU and Android GPU rows".

LiteRT-LM on the NPU (`litert-lm-npu`, cells `backend=npu engine-build=<tag>`)
is a side build too: a LiteRT-LM runtime build with the Qualcomm dispatch and
QNN libraries, flat in `/data/local/tmp/llmbench/engines/<tag>/`, the Hexagon
skel in `dsp/`. `main-20260821-selfbuilt` is this repo's own build
(`docs/dashboard-cells-v1.md` "LiteRT-LM on the NPU"); its binary has no host
copy and sits on the Galaxy S26 in `/data/local/tmp/litertlm_npu/`, its
libraries come from the same build's deploy directory (`$R` below):

```bash
E=/data/local/tmp/llmbench/engines/main-20260821-selfbuilt
adb shell mkdir -p $E/dsp
adb shell cp /data/local/tmp/litertlm_npu/litert_lm_advanced_main $E/
adb shell chmod +x $E/litert_lm_advanced_main
adb push $R/libLiteRtDispatch_Qualcomm.so $R/libGemmaModelConstraintProvider.so $E/
adb push $R/qnn/aarch64-android/libQnnHtp.so $R/qnn/aarch64-android/libQnnSystem.so \
    $R/qnn/aarch64-android/libQnnHtpV81Stub.so $E/
adb push $R/qnn/hexagon-v81/libQnnHtpV81Skel.so $E/dsp/
adb shell sha256sum $E/litert_lm_advanced_main $E/*.so $E/dsp/*.so
#   -> android/engine-pins.json "litert-lm": {"main-20260821-selfbuilt": {
#        "litert_lm_advanced_main_sha256": …, "so_files": {"libLiteRtDispatch_Qualcomm.so": …,
#        …, "dsp/libQnnHtpV81Skel.so": …}}}
```

The runner sets `LD_LIBRARY_PATH=$E` and
`ADSP_LIBRARY_PATH="$E/dsp;/system/lib/rfsa/adsp;/vendor/lib/rfsa/adsp;/dsp"`
and passes `--litert_dispatch_lib_dir=$E`; the witness reads
`$E/litert_lm_advanced_main` and the libs its pin lists, under the names the
pin gives them (`dsp/…` for the skel). Until the pin is written, the records
stamp `unknown (…)` and the runner stops that benchmark configuration before launch.

`v0.19.1-qnn247` (since 2026-11-09; the forced-count row
`matrices/native-benchmark-1024x256-litert-npu-v1-android-s26.cells`) is
LiteRT-LM v0.19.1's `litert_lm_advanced_main` built from the tag with its own
Qualcomm dispatch library, the two libraries the tool loads
(`libGemmaModelConstraintProvider.so`, `libwebgpu_dawn.so`, the tag's prebuilt
ones) and the QNN libraries of QAIRT 2.47.0.260601, the SDK the build and the
bundle's ahead-of-time compile used (the pin's `built` says how). It has no
host copy in this repo; the pin lists all twelve files by sha256. From a
directory `$K` holding the set (flat, the skel in `dsp/`):

```bash
E=/data/local/tmp/llmbench/engines/v0.19.1-qnn247
adb shell mkdir -p $E/dsp
adb push $K/litert_lm_advanced_main $K/lib*.so $E/
adb push $K/dsp/libQnnHtpV81Skel.so $E/dsp/
adb shell chmod +x $E/litert_lm_advanced_main
adb shell sha256sum $E/litert_lm_advanced_main $E/*.so $E/dsp/*.so   # = the pin's
```

No compiler plugin goes into `$E`: LiteRT looks for one in the dispatch
directory and below it, and an ahead-of-time bundle needs none.

LiteRT-LM on the CPU or the GPU on a build other than the flat pin (cells
`backend=cpu|gpu engine-build=<tag>`, arms `litert-lm-cpu` / `litert-lm-gpu`;
since 2026-10-20) sits flat in `/data/local/tmp/llmbench/engines/<tag>/` too:
its `litert_lm_main`, its `litert_lm_advanced_main` and the prebuilt
libraries of the commit it was built at, the same set of files the flat build has.
The runner starts the tools by absolute path with `LD_LIBRARY_PATH=$E` (the
accelerator and sampler libraries load by name), runs the flat build's
commands, and the witness reads both tools and the seven libs against the
tag's pin; the flat pinned build is never touched, so the weekly rows keep
it.

Omit `ynnpack=` to keep the `litert-lm-cpu` arm and pass no flag.
Through v0.20.x this ran XNNPACK here. LiteRT-LM v0.21.0 defaults to `auto`.
On Android a build with YNNPACK can choose it for non-Gemma models with SDPA
ops and no `odml.fused_sdpa_cache_update` op. Android LiteRT-LM CPU rows
with `engine-build=<tag>` can override that choice except on endurance,
ASR and vision-language tasks.

| Cells option | Runner option | Engine flag | Arm |
| --- | --- | --- | --- |
| `ynnpack=1` | `--ynnpack` | `--enable_ynnpack=true` | `litert-lm-cpu-ynnpack` |
| `ynnpack=0` | `--no-ynnpack` | `--enable_ynnpack=false` | `litert-lm-cpu-xnnpack` |

Enabling YNNPACK requires a build with `--define=litert_enable_ynnpack=true`.
Endurance rows reject `ynnpack=` and run the flat pinned
`litert_lm_endurance_main` without a YNNPACK flag.

LiteRT-LM CPU speed and endurance records report `conditions.ynnpackRequested` (`default`,
`on`, `off`), `ynnpackMode` (the settings echo before compilation, or `null`)
and `ynnpackLines`. Its `ops` and `partitions` fields count per-op log lines
and delegation lines reporting positive YNNPACK partitions. A single line
reporting 284 partitions counts once. `cpuKernels` is `ynnpack` for a
positive `YNNPackDelegate` delegation, `xnnpack` for positive
`TfLiteXNNPackDelegate` delegations alone and `unknown` with neither.
The summary's column `cpu_library` says for every LiteRT-LM CPU row which
library did the arithmetic, `xnnpack`, `ynnpack` or `both`, with the operations
each took where the log has them (`scripts/cpu_library.py`).
The side build's `enableYnnpack` stays true only for an explicit request to
enable YNNPACK. A side build that logs no YNNPACK lines when asked for it,
or any when disabled, gets `backend-not-registered` and `backendOffReason`.
Without a flag, the side build accepts YNNPACK lines only with an
`enable_ynnpack: auto` echo. A missing echo gives no exemption.

Since 2026-11-03 a side build reads the model through a link of its own,
`$E/models/<file>` → the pushed copy
in `models/`: LiteRT-LM names its caches after the model path, so the build's
GPU program and weight caches and XNNPACK cache sit beside its link, apart from
the flat build's. Its firstEver marker is `<file>.<backend>.<tag>.sidecache…cachebuilt`,
with `cpu-ynnpack` or `cpu-xnnpack` in place of `cpu` for an explicit override.
On the GPU it counts only while the program cache beside the link is there.
`v0.19.0-pregpu` (2026-11-03) is v0.19.0 at the pin's commit with Google's
prebuilt GPU accelerator loaded at run time instead of the one built from source
(`LITERTLM_TAG=v0.19.0 LITERTLM_GPU_ACCELERATOR=prebuilt
android/scripts/build_litert_lm_main.sh`; the top-k sampler stays the source
build's, as the tag ships no prebuilt sampler); its pin carries
`engine_version: v0.19.0`, so its rows stamp v0.19.0 and name the build in
`conditions.engineBuild`. `v0.20.0-pregpu` (2026-11-30) is the same form at
v0.20.0, whose tag ships no prebuilt GPU accelerator: the accelerator is the
`libLiteRtClGlAccelerator.so` of `com.google.ai.edge.litert:litert-gpu:2.4.0`
(Google Maven), which `com.google.ai.edge.litertlm:litertlm-android:0.20.0`
depends on; the engine loads it when it finds no `libLiteRtGpuAccelerator.so`.
`v0.21.0-pregpu` (2026-12-18), the build of every weekly Android GPU row since
2026-12-19, is the same form at v0.21.0 with `litert-gpu:2.5.0` (its exact source
and sha256: `built` in `android/engine-pins.json`). The v0.20.0 commands:

```bash
curl -fLO https://dl.google.com/android/maven2/com/google/ai/edge/litert/litert-gpu/2.4.0/litert-gpu-2.4.0.aar
shasum -a 256 litert-gpu-2.4.0.aar    # 9bf935660d3ba33c45e43345fe77b7f4cc0d8f63ec8e007e45994863254385b2
unzip -p litert-gpu-2.4.0.aar jni/arm64-v8a/libLiteRtClGlAccelerator.so > libLiteRtClGlAccelerator.so
shasum -a 256 libLiteRtClGlAccelerator.so    # 0dfc0b9df32eb05905450b6f31648f835cac93a7c2e757479275630258bdf130
LITERTLM_TAG=v0.20.0 LITERTLM_GPU_ACCELERATOR=prebuilt \
  LITERTLM_GPU_ACCELERATOR_SO="$PWD/libLiteRtClGlAccelerator.so" \
  LITERTLM_GPU_ACCELERATOR_SOURCE="com.google.ai.edge.litert:litert-gpu:2.4.0 (Google Maven), its jni/arm64-v8a/libLiteRtClGlAccelerator.so" \
  android/scripts/build_litert_lm_main.sh
```

After any LiteRT-LM Android build, read one GPU
launch's log: unless it says `Dynamically loaded GPU
accelerator(libLiteRtGpuAccelerator.so) registered` (on `v0.20.0-pregpu`,
`v0.20.1-pregpu` and `v0.21.0-pregpu`: `accelerator(libLiteRtClGlAccelerator.so)`), measure no GPU row on that
build. Every GPU record names it in `conditions.gpuAccelerator` (with
`gpuAcceleratorLine`), and the post holds a GPU row that is not
`prebuilt-dynamic` (`gpu-accelerator-static`, docs/session-check-v1.md).

```bash
E=/data/local/tmp/llmbench/engines/main-b7c40ea81
adb shell mkdir -p $E
adb push android/bin/main-b7c40ea81/litert_lm_main android/bin/main-b7c40ea81/litert_lm_advanced_main \
    android/bin/main-b7c40ea81/*.so $E/
adb shell chmod 755 $E/litert_lm_main $E/litert_lm_advanced_main
adb shell "cd $E && sha256sum litert_lm_main litert_lm_advanced_main *.so"   # against the build's SHA256SUMS
```

## ONNX Runtime GenAI (the `onnxruntime-genai-cpu` rows)

The official onnxruntime-genai 0.17.0 release AAR is CPU-only and ships no
`libonnxruntime.so` (GenAI dlopens it from `ORT_LIB_PATH`), so its runtime dir on
the phone, `/data/local/tmp/llmbench/ortgenai-0.17.0-p2-ort1.32.0/`, holds the AAR's
`libonnxruntime-genai.so` and `libmat.so`, Maven onnxruntime-android 1.32.0's
`libonnxruntime.so`, the harness driver `ortgenai_run`
(`android/ortgenai/ortgenai_run.cpp`: one or more passes per process, the model
folder's chat template, greedy, EOS or the budget) and the upstream
`model_benchmark`. `android/ortgenai/build_android.sh` fetches both AARs and the
upstream sources by sha256 and builds into `android/bin/ortgenai-0.17.0-p2-ort1.32.0/`
(gitignored; `MANIFEST.txt`).

```bash
android/ortgenai/build_android.sh                  # NDK; -> android/bin/ortgenai-0.17.0-p2-ort1.32.0/
O=/data/local/tmp/llmbench/ortgenai-0.17.0-p2-ort1.32.0
adb shell mkdir -p $O
(cd android/bin/ortgenai-0.17.0-p2-ort1.32.0 && adb push libonnxruntime-genai.so libmat.so libonnxruntime.so ortgenai_run model_benchmark $O/)
adb shell chmod +x $O/ortgenai_run $O/model_benchmark
```

The dashboard job's evening step sends the folder by itself when a phone lacks it and `android/bin/` has it. A folder on a phone is
never written over, so a changed program comes with a new folder name (`run_cell.ORTGENAI_FOLDER`; `ortgenai/`, without a version,
held the programs of the records with one pass a launch, and `ortgenai-0.17.0-p2/` ONNX Runtime 1.30.0).

From ONNX Runtime 1.30.0 to 1.32.0 (2026-12-25) one file changed, `libonnxruntime.so`. A host that has the folder of 1.30.0 makes
the new one without the NDK; the evening step compares every file with the pin before it sends the folder:

```bash
A=android/bin/ortgenai-0.17.0-p2
B=$A-ort1.32.0
mkdir -p $B
cp $A/libonnxruntime-genai.so $A/libmat.so $A/ortgenai_run $A/model_benchmark $B/
curl -fLO https://repo1.maven.org/maven2/com/microsoft/onnxruntime/onnxruntime-android/1.32.0/onnxruntime-android-1.32.0.aar
unzip -o -j onnxruntime-android-1.32.0.aar jni/arm64-v8a/libonnxruntime.so -d $B
```

The witness reads `$O/ortgenai_run` and the three libraries beside it against
`android/engine-pins.json` "onnxruntime-genai" "0.17.0-ort1.32.0" (a library that is not the
pin's stamps `unknown`), and the runner starts the engine with
`LD_LIBRARY_PATH=$O ORT_LIB_PATH=$O/libonnxruntime.so ORT_DISABLE_TELEMETRY=1`
(`ortgenai_run` refuses to run without the last one). The model is a GenAI folder
(cells `file=` + `revision=`): the runner fetches that folder into the host's HF
cache, pushes it file by file to `/data/local/tmp/llmbench/models/<repo>_<folder
name>/`, where it stays like other model files (0.5 to 2.9 GB: remove it with `adb shell rm -r`).
A list that the nightly job starts removes it at its end (`BENCH_ORTGENAI_KEEP_MODEL=1` keeps it there too). Its recipe label comes
from `models/ortgenai-recipes.json`; a folder without an entry is refused before
any push. `docs/ortgenai-arm-v1.md`.

## Run

```bash
# one cell
python3 android/bench/run_cell.py --runtime litert-lm --backend gpu \
    --model-id litert-community/Qwen3-0.6B --task short-chat --runs 3 \
    --out results/raw/$(date +%F)-android-smoke/app-path-android

# a cells file (anchors first, interleaved rounds, thermal gate)
CAMPAIGN=$(date +%F)-android python3 android/bench/run_campaign.py \
    matrices/release-regression-litert.cells

# or the top-level driver (runs the mac/iphone/android configurations listed in the file)
./bench matrix matrices/release-regression-litert.cells --platform android
```

Records land as schema-v1 JSON under `results/raw/<campaign>/app-path-android/`
(the `app-path*` glob build_summary.py already reads) with the raw console log
next to each record (stored-report-rule). `python3 scripts/build_summary.py`
then folds them into `results/summary/device-runs.csv` with `platform=android`,
and the leaderboard renders the android section automatically.

The campaign runner applies the same checks to each set of runs automatically: thermal
gate, ≥`COOLDOWN` between runs, one-driver-per-device lock, capture gate with
quarantine + one retry (`methodology/android.md`), and automatic `firstEver`
labelling of engine-cache-build runs via an on-device marker. Verify the whole
driver with no phone attached:

```bash
python3 android/bench/selftest.py      # fake adb; CI runs this on every push
```

## Allocated-context prompt rounds

The S26 long-context cells opt into a separate round mode:

```bash
ROUNDS=2 COOLDOWN=30 THERMAL_WAIT=600 BENCH_CPU_MASK= BENCH_ANDROID_SERIAL=<serial> python3 android/bench/run_campaign.py matrices/dashboard-longctx-v1-android-s26-qwen06.cells --dry-run
```

With `ROUNDS` every launch has the same rest before it, `COOLDOWN`, whatever `cooldown=` a row
has. A launch that fills an engine's cache is in no number, and no launch takes its place;
`CACHES_FIRST=<seconds>` makes one launch for each such cache before round 1, with that rest.

The dry-run only prints JSON launch plans and exclusions; it does not probe a
device, acquire a lock, download, or write a campaign. Actual captures need a
fresh campaign and an explicit serial. Choose the per-model files for separate
sets of runs. Keep each set separate and keep the paired allocations in the same set.
Every cell launches once per round, the whole order reverses on even rounds,
the anchor appears once per round, and automatic gate retries are disabled.
The round-mode cooldown is COOLDOWN (30 s for this leg), without the legacy
per-row 120/300 s overrides; the nominal thermal gate remains in place.

LiteRT prompt tasks with explicit context-tokens use advanced_main, with two
fresh Conversations in one engine. Benchmark logging is enabled with both
synthetic token counts zero, preserving the real templated prompt and native
output cap. Iteration records are cold and warm, have separate counters, and
share their launch log, elapsed time, RSS and start/end device-state samples.
The v0.16.0 CLI has no sampler-parameter flags, so sampling stays labelled
engine-default. Missing/mismatched max_tokens witnesses, incomplete iterations
and Invalid-decode messages are flagged. Plain prompt tasks without explicit
context and all native-benchmark command strings retain their old paths.
Upstream v0.16.0 benchmark mode also sets SingleThreadedExecution in the engine
settings; this does not specify the CPU kernel thread-pool size.

Every text task of LiteRT-LM and llama.cpp makes two passes in
one launch, the second counts, and both engines write a cold and a warm record
(methodology/android.md, "Regimes"). In records without `conditions.countedPass`
the llama.cpp control was the single-turn llama-cli command and
recorded cold-process, with no warm partner. Run longctx_ab_report.py separately
with --regime cold, warm, or cold-process; Android files are loaded only from
the selected campaign's app-path-android directory. Quarantines are excluded,
protocol-invalid rates are suppressed, and non-nominal starts remain visible
so the reviewer can decide whether to include the set of runs. No per-iteration temperature or memory is inferred
from the per-launch samples.

## Endurance runs (endurance-chat-<N>m)

30-minute multi-turn chat runs — one engine process, one conversation
whose KV accumulates, rollover instead of silent widening, per-turn
decode/memory/thermal/degeneracy series (`methodology/endurance.md`,
Android section). The stock CLIs cannot run this (one message per process /
interactive-only `--multi_turns`), so the Android benchmarks use a driver built
against the pinned tag:

```bash
android/scripts/build_litert_lm_endurance.sh          # bazel; ~10-20 min cold
adb push android/bin/v0.16.0/litert_lm_endurance_main /data/local/tmp/llmbench/
adb shell chmod +x /data/local/tmp/llmbench/litert_lm_endurance_main
CAMPAIGN=$(date +%F)-s26-endurance BENCH_CPU_MASK= \
  python3 android/bench/run_campaign.py matrices/endurance-android.cells
```

Each configuration runs once (runs=1). Keep its results separate. For each configuration the
campaign dir gets the schema-v1 record, a `.turns.ndjson` per-turn sidecar
written as turns complete (a crash keeps its evidence), and the raw console
log. The selftest covers this path too — the endurance wiring is proven in
CI on every push, no phone attached.
