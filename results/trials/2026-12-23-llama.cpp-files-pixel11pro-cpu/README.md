# llama.cpp b13368 on the Pixel 11 Pro's CPU: the maker's two Android files, and builds with KleidiAI

Pixel 11 Pro, 2026-12-23, 22:13 to 22:29 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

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
| A | 83.3, 79.1 | 37.5, 39.1 | 23.1, 23.7 |
| U | 160.1, 161.9 | 17.2, 36.5 | 23.3, 15.4 |
| C | 434.2, 436.6 | 43.6, 43.3 | 9.0, 9.0 |
| K | 84.7, 84.3 | 36.8, 35.7 | 23.0, 23.2 |
| W | 154.0, 143.3 | 32.9, 38.3 | 16.6, 16.1 |
| D | 507.4, 507.3 | 43.0, 42.7 | 8.6, 8.7 |

- **Order of the counted launches:** K A U C W D D W C U A K. Each launch is a new process. After each launch the phone rests for 45 seconds, and then the next one waits until the clock limit of every core is at 95 % of its maximum or higher.
- **Speeds** are the ones that the program prints. The whole task is computed from them (prompt tokens / prompt speed + reply tokens / reply speed), without loading. Where a log does not give the number of prompt tokens, it is 1,355 for Qwen3 and 1,123 for Gemma 4, as the stored records count this text; `-` for a short chat without it.
- **`launches.tsv`** has one line a launch with the battery's temperature before it and the lowest clock limit during it, in percent of the highest seen in this trial. In the logs, `CEIL` lines are those limits, one number for each group of cores, every half second.
- One model, one file, one text. The first launch of U ran while the phone lowered its clock and replied at 17.2 tok/s.
- The replies of A and C (38 and 43 tok/s) are two launches each, and the 21 stored records of this phone with this model and text, from an older build (b11721) and another file (Q4_K_M), reply at 29.4 to 50.9 tok/s, most of them at 46 to 51. So no gain in the reply is claimed.
- The Snapdragon file prints one error at the start, because this phone has no Qualcomm DSP, and goes on without it. One of its libraries asks for `libOpenCL.so`, so it was started with `/vendor/lib64` in LD_LIBRARY_PATH. A start without it was not tried.
- K, W and D run builds of ours that are not published, so nobody can repeat these three settings from a released file.
- In these logs, `trial` stands for one folder on the phone. Carriage returns were taken out; nothing else was changed.
- The first log (`look` in its name) shows how C, D and W start and is not counted. A and U have no such log. Where it says "offloaded 29/29 layers to GPU", no GPU library was loaded, and every buffer is a CPU buffer. The model file's checksum is the published one; it was not read on the phone.

| public file | sha256 |
|---|---|
| https://github.com/ggml-org/llama.cpp/releases/download/b13368/llama-b13368-bin-android-arm64.tar.gz | `a0c7515f835dcc79ee53e67d4153fe90c7737539ef4d77ecacbe7ed3233f8c84` |
| https://github.com/ggml-org/llama.cpp/releases/download/b13368/llama-b13368-bin-android-arm64-snapdragon.tar.gz | `dcce19413c25b302410848bd38c3ca2af44839f4fb72933778870e914fdd83af` |
| https://huggingface.co/ggml-org/Qwen3-0.6B-GGUF/blob/afe8ad3577aa22500b3cd1c880f153b3b0e1cae8/Qwen3-0.6B-Q4_0.gguf | `da2572f16c06133561ce56accaa822216f2391ef4d37fba427801cd6736417d4` |
