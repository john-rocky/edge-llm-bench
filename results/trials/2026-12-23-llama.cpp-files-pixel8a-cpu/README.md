# llama.cpp b13368 on the Pixel 8a's CPU: the maker's two Android files, and builds with KleidiAI

Pixel 8a, 2026-12-23, 23:55 to 2026-12-24, 00:14 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

| setting | what ran |
|---|---|
| A | the general Android file |
| U | the general Android file with `-ub 60` |
| C | the Snapdragon file, kept on the CPU (`-ngl 0 --device none`) |
| K | the general Android file, its CPU libraries built again with `-DGGML_CPU_KLEIDIAI=ON` |
| W | the same as K with `-ub 60` |
| D | our build after the maker's guide for Android with KleidiAI (docs/build.md) |

**Qwen3 0.6B, the 1K text, 256 tokens of reply**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 51.6, 43.5 | 21.8, 15.2 | 38.0, 48.0 |
| U | 90.4, 83.9 | 21.9, 18.6 | 26.7, 29.9 |
| C | 237.9, 224.7 | 24.1, 23.1 | 16.3, 17.1 |
| K | 54.2 | 21.6 | 36.9 |
| W | 86.2, 81.4 | 21.5, 17.7 | 27.6, 31.1 |
| D | 205.3, 205.9 | 22.4, 22.5 | 18.0, 18.0 |

- **Order of the counted launches:** K A U C W D D W C U A. Each launch is a new process. After each launch the phone rests for 60 seconds, and then the next one waits until the clock limit of every core is at 95 % of its maximum or higher.
- **Speeds** are the ones that the program prints. The whole task is computed from them (prompt tokens / prompt speed + reply tokens / reply speed), without loading. Where a log does not give the number of prompt tokens, it is 1,355 for Qwen3 and 1,123 for Gemma 4, as the stored records count this text; `-` for a short chat without it.
- **`launches.tsv`** has one line a launch with the battery's temperature before it and the lowest clock limit during it, in percent of the highest seen in this trial. In the logs, `CEIL` lines are those limits, one number for each group of cores, every half second.
- All launches ran on four of the nine cores (`taskset f0`). One model, one file, one text; the short chat and a Q4_K_M file did not run.
- **The phone lowered its clock during some launches** (`lowest_clock_limit_pct` in `launches.tsv`), so the slow settings may lose more than they would on a cool phone, and the size of the gain is provisional. Even so the slower launch of C (17.1 s) is faster than the faster one of U (26.7 s). At full clock limits, one launch a setting, C replies at 24.1 tok/s and A, U, K and W at 21.5 to 21.9 (D had no such launch); no gain in the reply is claimed.
- K ran once.
- The Snapdragon file prints one error at the start, because this phone has no Qualcomm DSP, and goes on without it. It was started with `/vendor/lib64` in LD_LIBRARY_PATH, as on the Pixel 11 Pro.
- **K, W and D can be built again.** All three come from the tag b13368 of [llama.cpp](https://github.com/ggml-org/llama.cpp), commit `7b923e60af99239b876f33c192b736623ab573cf`, with no line changed, and Android's NDK 29.0.14206865. K and W are the general Android file with its seven `libggml-cpu-android_*.so` taken from the first build below, whose options are those of the release and `-DGGML_CPU_KLEIDIAI=ON`. D is the second build, the command of the tag's `docs/build.md`.
- Paths on the phone are shortened in these logs, a check file for the launches of C is left out of the command lines, and carriage returns were taken out; nothing else was changed.
- The first log (`look` in its name) shows how A, W, D and C start and is not counted. Where it says "offloaded 29/29 layers to GPU", no GPU library was loaded, and every buffer is a CPU buffer. The model file's checksum is the published one; it was not read on the phone.

| public file | sha256 |
|---|---|
| https://github.com/ggml-org/llama.cpp/releases/download/b13368/llama-b13368-bin-android-arm64.tar.gz | `a0c7515f835dcc79ee53e67d4153fe90c7737539ef4d77ecacbe7ed3233f8c84` |
| https://github.com/ggml-org/llama.cpp/releases/download/b13368/llama-b13368-bin-android-arm64-snapdragon.tar.gz | `dcce19413c25b302410848bd38c3ca2af44839f4fb72933778870e914fdd83af` |
| https://huggingface.co/ggml-org/Qwen3-0.6B-GGUF/blob/afe8ad3577aa22500b3cd1c880f153b3b0e1cae8/Qwen3-0.6B-Q4_0.gguf | `da2572f16c06133561ce56accaa822216f2391ef4d37fba427801cd6736417d4` |

Build for K and W:

```
cmake -G Ninja -B build -DCMAKE_TOOLCHAIN_FILE=$ANDROID_NDK/build/cmake/android.toolchain.cmake \
  -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-28 \
  -DCMAKE_INSTALL_RPATH='$ORIGIN' -DCMAKE_BUILD_WITH_INSTALL_RPATH=ON \
  -DGGML_BACKEND_DL=ON -DGGML_NATIVE=OFF -DGGML_CPU_ALL_VARIANTS=ON -DLLAMA_FATAL_WARNINGS=ON \
  -DGGML_OPENMP=OFF -DLLAMA_BUILD_BORINGSSL=ON \
  -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_TOOLS=ON -DLLAMA_BUILD_SERVER=ON \
  -DGGML_RPC=ON -DLLAMA_CONNECT=ON -DGGML_CPU_KLEIDIAI=ON
cmake --build build --config Release --target llama-cli llama-bench
```

Build for D:

```
cmake -G Ninja -S . -B build -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_TOOLCHAIN_FILE=$ANDROID_NDK/build/cmake/android.toolchain.cmake \
  -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-28 \
  -DGGML_CPU_KLEIDIAI=ON -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DGGML_LLAMAFILE=OFF -DLLAMA_OPENSSL=OFF
cmake --build build --config Release --target llama-cli llama-bench
```
