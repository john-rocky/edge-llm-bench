# llama.cpp b13368 on the Galaxy S26's CPU: which of the maker's two Android files, and `-ub 60`

Galaxy S26 (SM-S942Q), 2026-12-23, 20:46 to 21:13 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

| setting | what ran |
|---|---|
| A | the general Android file |
| U | the general Android file with `-ub 60` |
| C | the Snapdragon file, kept on the CPU (`-ngl 0 --device none`) |
| V | the Snapdragon file, kept on the CPU, with `-ub 60` |

**Qwen3 0.6B, the 1K text, 256 tokens of reply**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 78.5, 56.8 | 39.1, 28.5 | 23.8, 32.8 |
| U | 180.0, 166.1 | 37.1, 28.0 | 14.4, 17.3 |
| C | 390.3, 387.6 | 39.4, 39.9 | 10.0, 9.9 |
| V | 214.4, 208.9 | 39.7, 37.7 | 12.8, 13.3 |

**Gemma 4 E2B, the 1K text, 256 tokens of reply**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 73.4, 70.2 | 6.8, 14.1 | 52.9, 34.2 |
| U | 161.7, 154.5 | 4.4, 15.5 | 65.1, 23.8 |
| C | 305.6, 296.6 | 20.0, 20.7 | 16.5, 16.2 |

**Qwen3 0.6B, the short chat**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 282.8, 384.4 | 103.3, 102.5 | -, - |
| C | 388.6, 349.7 | 106.7, 107.9 | -, - |

**Gemma 4 E2B, the short chat**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 149.7, 139.8 | 28.9, 28.9 | -, - |
| C | 178.0, 189.7 | 31.3, 31.2 | -, - |

- **Order of the counted launches:** A U V C C V U A A U C C U A A C C A A C C A. Each launch is a new process. After each launch the phone rests for 45 seconds, and then the next one waits until the clock limit of every core is at 95 % of its maximum or higher.
- **Speeds** are the ones that the program prints. The whole task is computed from them (prompt tokens / prompt speed + reply tokens / reply speed), without loading. Where a log does not give the number of prompt tokens, it is 1,355 for Qwen3 and 1,123 for Gemma 4, as the stored records count this text; `-` for a short chat without it.
- **`launches.tsv`** has one line a launch with the battery's temperature before it and the lowest clock limit during it, in percent of the highest seen in this trial. In the logs, `CEIL` lines are those limits, one number for each group of cores, every half second.
- With the 1K text the general file replied slowly in some launches (Gemma 4 E2B: 6.8 and 14.1 tok/s, with `-ub 60` 4.4 and 15.5). In this phone's weekly run of that day's morning (`results/raw/2026-12-23-dashboard-v1-s26-a-android`) it replied at 20.6, 14.5 and 20.1 tok/s with the same model, build and text. So these launches say nothing about its reply to the 1K text, and the whole task is better compared with equal replies.
- In the short chat both launches of C reply faster than both of A: 8 % for Gemma 4 E2B and 4 % for Qwen3 0.6B. This chat is short (19 prompt tokens with Qwen3 0.6B), so its prompt speed swings from launch to launch.
- The first three logs (`look` in their names) write one token with the full log on and are not counted. Those of A and U name the CPU library that was loaded; that of C also lists the phone's GPU and NPU at the start, and puts 0 of 29 layers on the GPU and every buffer on the CPU.
- The looks of A and U say "offloaded 29/29 layers to GPU", the program's default. No GPU library was loaded, only the ones for RPC and the CPU, and every buffer in these logs is a CPU buffer. There is a look for Qwen3 0.6B only.
- With the 1K text C read the prompt at least 4.9 times (Qwen3 0.6B) and 4.0 times (Gemma 4 E2B) as fast as A: its slowest launch against the fastest of A. Against the fastest record of the general file in that morning's run (78.0 and 86.8 tok/s) it is 4.9 and 3.4 times.
- The checksums of the model files are the published ones; the stored records of this phone name the same checksums for these file names. The trial itself did not read them again.

| public file | sha256 |
|---|---|
| https://github.com/ggml-org/llama.cpp/releases/download/b13368/llama-b13368-bin-android-arm64.tar.gz | `a0c7515f835dcc79ee53e67d4153fe90c7737539ef4d77ecacbe7ed3233f8c84` |
| https://github.com/ggml-org/llama.cpp/releases/download/b13368/llama-b13368-bin-android-arm64-snapdragon.tar.gz | `dcce19413c25b302410848bd38c3ca2af44839f4fb72933778870e914fdd83af` |
| https://huggingface.co/unsloth/Qwen3-0.6B-GGUF/blob/50968a4468ef4233ed78cd7c3de230dd1d61a56b/Qwen3-0.6B-Q4_K_M.gguf | `ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a` |
| https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF/blob/0314792d7f1f7e229411f620751375812bb9faf2/gemma-4-E2B-it-Q4_K_M.gguf | `740185b21d22ceb83a11c3aa62ad5842ef32c70f6096d756bbee85a1e4ec34b8` |
