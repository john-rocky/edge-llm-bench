# llama.cpp b13368 on the Pixel 11 Pro's CPU: the general Android file with `-ub 60` and with flash attention off

Pixel 11 Pro, 2026-12-23, 17:29 to 17:39 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

| setting | what ran |
|---|---|
| A | as it is |
| B | with `-fa off` |
| U | with `-ub 60` |

**Qwen3 0.6B, the 1K text, 256 tokens of reply**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 79.3, 73.3 | 36.0, 33.8 | 24.2, 26.1 |
| B | 119.6, 119.8 | 31.4, 31.5 | 19.5, 19.4 |
| U | 143.7, 141.2 | 34.3, 35.6 | 16.9, 16.8 |

- **Order of the counted launches:** A B U U B A. Each launch is a new process. After each launch the phone rests for 60 seconds, and then the next one waits until the clock limit of every core is at 95 % of its maximum or higher.
- **Speeds** are the ones that the program prints. The whole task is computed from them (prompt tokens / prompt speed + reply tokens / reply speed), without loading. Where a log does not give the number of prompt tokens, it is 1,355 for Qwen3 and 1,123 for Gemma 4, as the stored records count this text; `-` for a short chat without it.
- **`launches.tsv`** has one line a launch with the battery's temperature before it and the lowest clock limit during it, in percent of the highest seen in this trial. In the logs, `CEIL` lines are those limits, one number for each group of cores, every half second.
- All launches ran on five of the seven cores (`taskset 7c`).
- The checksums of the model files are the published ones; the stored records of this phone name the same checksums for these file names. The trial itself did not read them again.

| public file | sha256 |
|---|---|
| https://github.com/ggml-org/llama.cpp/releases/download/b13368/llama-b13368-bin-android-arm64.tar.gz | `a0c7515f835dcc79ee53e67d4153fe90c7737539ef4d77ecacbe7ed3233f8c84` |
| https://huggingface.co/unsloth/Qwen3-0.6B-GGUF/blob/50968a4468ef4233ed78cd7c3de230dd1d61a56b/Qwen3-0.6B-Q4_K_M.gguf | `ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a` |
