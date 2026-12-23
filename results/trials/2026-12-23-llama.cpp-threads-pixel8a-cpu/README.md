# llama.cpp b13368 on the Pixel 8a's CPU: 4 threads against the engine's own number

Pixel 8a, 2026-12-23, 15:37 to 16:04 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

| setting | what ran |
|---|---|
| A | `-t 4` on four cores (`taskset f0`) |
| B | `-t 4`, no core mask |
| C | no `-t`, no core mask: the engine's own number |

**Qwen3 0.6B, the 1K text, 256 tokens of reply**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 49.4, 49.2 | 20.0, 20.2 | 40.2, 40.2 |
| B | 47.8, 38.4 | 18.9, 14.4 | 41.9, 53.1 |
| C | 45.3, 45.4 | 11.0, 9.2 | 53.2, 57.7 |

**Qwen3 0.6B, the short chat**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 82.8, 121.6 | 50.7, 50.5 | -, - |
| B | 59.2, 56.0 | 53.9, 55.4 | -, - |
| C | 44.9, 50.9 | 29.5, 29.8 | -, - |

- **Order of the counted launches:** A B C C B A A B C C B A. Each launch is a new process. After each launch the phone rests for 90 seconds, and then the next one waits until the clock limit of every core is at 95 % of its maximum or higher.
- **Speeds** are the ones that the program prints. The whole task is computed from them (prompt tokens / prompt speed + reply tokens / reply speed), without loading. Where a log does not give the number of prompt tokens, it is 1,355 for Qwen3 and 1,123 for Gemma 4, as the stored records count this text; `-` for a short chat without it.
- **`launches.tsv`** has one line a launch with the battery's temperature before it and the lowest clock limit during it, in percent of the highest seen in this trial. In the logs, `CEIL` lines are those limits, one number for each group of cores, every half second.
- The prompt of the short chat has 19 tokens, so its prompt speed swings from launch to launch.
- The checksums of the model files are the published ones; the stored records of this phone name the same checksums for these file names. The trial itself did not read them again.

| public file | sha256 |
|---|---|
| https://github.com/ggml-org/llama.cpp/releases/download/b13368/llama-b13368-bin-android-arm64.tar.gz | `a0c7515f835dcc79ee53e67d4153fe90c7737539ef4d77ecacbe7ed3233f8c84` |
| https://huggingface.co/unsloth/Qwen3-0.6B-GGUF/blob/50968a4468ef4233ed78cd7c3de230dd1d61a56b/Qwen3-0.6B-Q4_K_M.gguf | `ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a` |
