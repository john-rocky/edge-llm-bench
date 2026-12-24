# llama.cpp on the Galaxy S26's GPU: b13642 against b11469

Galaxy S26 (SM-S942Q), 2026-12-23, 18:15 to 18:54 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

| setting | what ran |
|---|---|
| A | b11469, the Snapdragon file, `-t 6` |
| C | b13642, the Snapdragon file, `-t 4` as in its maker's start script |

**Qwen3 1.7B, the 1K text, 256 tokens of reply**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 645.9, 643.6 | 27.3, 27.4 | 11.5, 11.4 |
| C | 1191.9, 1214.7 | 27.4, 27.3 | 10.5, 10.5 |

**Qwen3 1.7B, the short chat**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 175.6, 180.6 | 41.1, 41.4 | 3.2, 3.2 |
| C | 401.7, 401.4 | 40.7, 40.7 | 3.2, 3.2 |

**Gemma 4 E2B, the 1K text, 256 tokens of reply**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 318.2, 316.0 | 20.7, 18.5 | 15.9, 17.4 |
| C | 1676.2, 1675.6 | 28.6, 28.9 | 9.6, 9.5 |

**Gemma 4 E2B, the short chat**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 70.5, 73.0 | 28.2, 28.3 | 4.8, 4.8 |
| C | 230.5, 258.4 | 32.6, 32.5 | 4.0, 4.0 |

**Qwen3 4B, the 1K text, 256 tokens of reply**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 253.8, 249.8 | 14.9, 14.3 | 22.5, 23.3 |
| C | 489.4, 488.2 | 19.7, 19.6 | 15.8, 15.8 |

**Qwen3 4B, the short chat**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 99.6, 96.3 | 20.7, 20.6 | 6.4, 6.4 |
| C | 218.1, 194.8 | 21.6, 21.6 | 6.0, 6.0 |

- **Order of the counted launches:** A C C A A C C A A C C A A C C A A C C A A C C A. Each launch is a new process. After each launch the phone rests for 60 seconds, and then the next one waits until the clock limit of every core is at 95 % of its maximum or higher.
- **Speeds** are the ones that the program prints. The whole task is computed from them (prompt tokens / prompt speed + reply tokens / reply speed), without loading. Where a log does not give the number of prompt tokens, it is 1,355 for Qwen3 and 1,123 for Gemma 4, as the stored records count this text; `-` for a short chat without it.
- **`launches.tsv`** has one line a launch with the battery's temperature before it and the lowest clock limit during it, in percent of the highest seen in this trial. In the logs, `CEIL` lines are those limits, one number for each group of cores, every half second.
- Both settings run with `-ngl 99 -fa on -ub 1024 --device GPUOpenCL`. They differ in the build and in the number of CPU threads, so the gain belongs to both together.
- The first launch of each build (`w`) compiles its GPU programs and is not counted.
- The checksums of the model files are the published ones; the stored records of this phone name the same checksums for these file names. The trial itself did not read them again.

| public file | sha256 |
|---|---|
| https://github.com/ggml-org/llama.cpp/releases/download/b11469/llama-b11469-bin-android-arm64-snapdragon.tar.gz | `669e18399eb95a9ab8cd53077bf790b4b4b165a247e638cc2ed83755e310f065` |
| https://github.com/ggml-org/llama.cpp/releases/download/b13642/llama-b13642-bin-android-arm64-snapdragon.tar.gz | `a8ce5aa9a213bf1d891486eac721333fd9bf29dacb6532d2a88bd9ca0f72a51d` |
| https://huggingface.co/unsloth/Qwen3-1.7B-GGUF/blob/d7f544eead698dbd1f15126ef60b45a1e1933222/Qwen3-1.7B-Q4_K_M.gguf | `b139949c5bd74937ad8ed8c8cf3d9ffb1e99c866c823204dc42c0d91fa181897` |
| https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF/blob/0314792d7f1f7e229411f620751375812bb9faf2/gemma-4-E2B-it-Q4_K_M.gguf | `740185b21d22ceb83a11c3aa62ad5842ef32c70f6096d756bbee85a1e4ec34b8` |
| https://huggingface.co/unsloth/Qwen3-4B-GGUF/blob/22c9fc8a8c7700b76a1789366280a6a5a1ad1120/Qwen3-4B-Q4_K_M.gguf | `f6f851777709861056efcdad3af01da38b31223a3ba26e61a4f8bf3a2195813a` |
