# ExecuTorch on the Pixel 8a's CPU: v1.6.0 against v1.5.1

Pixel 8a, 2026-12-19, 06:02 to 06:19 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

**Qwen3 0.6B, 1,024 prompt tokens and 256 reply tokens, three launches a side**

| release | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| v1.5.1 | 220.8, 216.2, 189.9 | 11.4, 10.9, 10.2 | 27.1, 28.3, 30.4 |
| v1.6.0 | 214.4, 247.2, 201.4 | 11.6, 12.4, 11.1 | 26.8, 24.7, 28.2 |

- **No difference is shown.** In the middle of three launches v1.6.0 reads the prompt -0.8 % and replies +6.8 %, and the ranges of the two releases overlap at both.
- **Order:** v1.5.1, v1.6.0, v1.6.0, v1.5.1, v1.5.1, v1.6.0. Each launch is a new process after two minutes of rest. The clock limit of every core stayed at 100 % of its maximum.
- **Both releases ran the same file**, our own export with v1.5.1 (`own-export/Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048`, 468,633,472 bytes), in the program `et_native_bench` (`docs/executorch-arm-v1.md`), with the engine's own number of threads and no core mask. With `--cpu_threads=4` the two were not compared.
- **The log is a summary:** one line a launch, and before them the first words that each release writes to one question. The full output of the launches is not in this folder.
