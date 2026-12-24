# ExecuTorch v1.5.1 on the Pixel 8a's CPU: 4 threads against the engine's own number

Pixel 8a, 2026-12-23, 12:40 to 12:50, 13:06 to 13:10 and 13:39 to 13:49 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

| setting | what ran |
|---|---|
| A | the engine's own number (9 threads) on four cores (`taskset f0`) |
| B | `--cpu_threads=4` on four cores (`taskset f0`) |
| C | `--cpu_threads=4` on five cores (`taskset 1f0`) |
| D | `--cpu_threads=4`, no core mask |
| E | the engine's own number, no core mask |

**launches 1 to 6, Qwen3 0.6B, the 1K text, 256 tokens of reply**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 202.7, 200.3 | 11.3, 11.3 | 29.2, 29.4 |
| B | 220.5, 220.8 | 16.2, 15.9 | 21.9, 22.2 |
| C | 209.8, 201.6 | 15.7, 15.6 | 22.7, 23.1 |

**launches 7 to 10, Qwen3 0.6B, the short chat**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 211.1, 211.1 | 33.4, 32.9 | 3.9, 3.9 |
| B | 220.9, 234.6 | 59.3, 58.9 | 2.2, 2.2 |

**launches 11 to 16, Qwen3 0.6B, the 1K text, 256 tokens of reply**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| B | 222.1, 221.9 | 16.6, 16.2 | 21.4, 21.8 |
| D | 204.2, 190.3 | 16.3, 16.1 | 22.3, 23.0 |
| E | 251.0, 243.5 | 9.3, 9.5 | 32.9, 32.3 |

- **Order of the counted launches:** A B C C B A A B B A B D E E D B. Each launch is a new process. After each launch the phone rests for 60 (launches 7 to 10: 30) seconds, and then the next one waits until the clock limit of every core is at 95 % of its maximum or higher.
- **Speeds** are the ones that the program prints. The whole task is computed from them (prompt tokens / prompt speed + reply tokens / reply speed), without loading. Where a log does not give the number of prompt tokens, it is 1,355 for Qwen3 and 1,123 for Gemma 4, as the stored records count this text; `-` for a short chat without it.
- **`launches.tsv`** has one line a launch with the battery's temperature before it and the lowest clock limit during it, in percent of the highest seen in this trial. In the logs, `CEIL` lines are those limits, one number for each group of cores, every half second.
- Three series: launches 1 to 6, 7 to 10 and 11 to 16. Compare the settings within a series.
- The model is our own export, Qwen3 0.6B as `own-export/Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048`, sha256 `2517e337fbe6da0850a9bc1dfbe015690def3aedc362534429744735e9e110a3`. `docs/executorch-arm-v1.md` has the commands that make it and the ones that build `llama_main` from the release tag.
