# llama.cpp b13642 on the Galaxy S26's GPU: with and without `GGML_OPENCL_FA_GMEM=1`

Galaxy S26 (SM-S942Q), 2026-12-24, 00:11 to 00:32 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

| setting | what ran |
|---|---|
| P | as its maker's start script runs it (`-ub 1024`) |
| G | the same with `GGML_OPENCL_FA_GMEM=1`, which computes the attention in the GPU's on-chip memory |
| H | the same as G with `-ub 512` |

**Gemma 4 E2B, the 1K text, 256 tokens of reply**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| P | 1676.8, 1672.4 | 27.0, 27.8 | 10.2, 9.9 |
| G | 1807.5, 1773.7 | 31.4, 31.5 | 8.8, 8.8 |
| H | 1781.0, 1566.6 | 32.2, 28.8 | 8.6, 9.6 |

**Gemma 4 E2B, 1,024 / 256 in llama-bench**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| P | 1983.0 | 23.9 | 11.2 |
| G | 2118.0 | 26.2 | 10.3 |

**Qwen3 0.6B, the 1K text, 256 tokens of reply**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| P | 2499.9, 2491.7 | 39.8, 39.2 | 7.0, 7.1 |
| G | 2635.4, 2630.9 | 79.5, 79.6 | 3.7, 3.7 |
| H | 2604.5, 2651.1 | 79.4, 79.5 | 3.7, 3.7 |

**Qwen3 0.6B, 1,024 / 256 in llama-bench**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| P | 2850.9 | 38.1 | 7.1 |
| G | 2842.0 | 78.0 | 3.6 |

- **Order of the counted launches:** P G H P G H G P P G H P G H G P. Each launch is a new process. After each launch the phone rests for 45 seconds, and then the next one waits until the clock limit of every core is at 95 % of its maximum or higher.
- **Speeds** are the ones that the program prints. The whole task is computed from them (prompt tokens / prompt speed + reply tokens / reply speed), without loading. Where a log does not give the number of prompt tokens, it is 1,355 for Qwen3 and 1,123 for Gemma 4, as the stored records count this text; `-` for a short chat without it.
- **`launches.tsv`** has one line a launch with the battery's temperature before it and the lowest clock limit during it, in percent of the highest seen in this trial. In the logs, `CEIL` lines are those limits, one number for each group of cores, every half second.
- All settings run the Snapdragon file with `-t 4 -ngl 99 -fa on --device GPUOpenCL`. The maker's page on OpenCL names the variable, which is off by default. In the logs the lines with `kernel_flash_attn_gmem` show that G and H ran the new path and P did not.
- The 1,024 / 256 rows ran `llama-bench` (its own `-ub 512` and `-fa auto`), one launch a setting with three repetitions; the table has their mean.
- **The replies are not the same text.** G and H differ from P from word 115 of 191 on (Gemma 4 E2B) and from word 73 of 207 on (Qwen3 0.6B). Both read as sensible answers; whether the answers get worse over many questions was not measured. Two launches of one setting write the same text.
- Two models. Others may gain more, less or nothing.
- Launches 1, 10 and 11 (`look` in their names) are not counted.
- The lines `ggml_opencl: cache HIT`, one for each GPU program that was read from the cache (about 350 a launch), were taken out of these logs, and so were carriage returns and the shell lines around each command; nothing else was changed.
- The checksums of the model files are the published ones; the stored records of this phone name the same checksums for these file names. The trial itself did not read them again.

| public file | sha256 |
|---|---|
| https://github.com/ggml-org/llama.cpp/releases/download/b13642/llama-b13642-bin-android-arm64-snapdragon.tar.gz | `a8ce5aa9a213bf1d891486eac721333fd9bf29dacb6532d2a88bd9ca0f72a51d` |
| https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF/blob/0314792d7f1f7e229411f620751375812bb9faf2/gemma-4-E2B-it-Q4_K_M.gguf | `740185b21d22ceb83a11c3aa62ad5842ef32c70f6096d756bbee85a1e4ec34b8` |
| https://huggingface.co/unsloth/Qwen3-0.6B-GGUF/blob/50968a4468ef4233ed78cd7c3de230dd1d61a56b/Qwen3-0.6B-Q4_K_M.gguf | `ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a` |
