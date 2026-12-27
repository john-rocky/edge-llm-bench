# llama.cpp b13368 on the Galaxy S26's CPU: a Q4_0 file beside the Q4_K_M file, LFM3 1.7B and Qwen3 4B

Galaxy S26 (SM-S942Q), 2026-12-28, 00:34 to 01:00 JST. A trial of two public files of one model: its launches compare with each other only. No page and no table of rows reads this folder.

The second pass of each launch. The whole task is the time for the prompt and the time for the reply together:

| model, task | file | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|---|
| LFM3 1.7B, 1K text | Q4_0 | 263.3, 151.9 | 42.7, 30.9 | 12.1, 18.8 |
| LFM3 1.7B, 1K text | Q4_K_M | 136.2, 117.5 | 28.3, 27.8 | 20.8, 22.8 |
| LFM3 1.7B, short chat | Q4_0 | 186.2, 186.0 | 43.2, 51.0 | 3.05, 2.60 |
| LFM3 1.7B, short chat | Q4_K_M | 147.6, 141.7 | 39.6, 43.2 | 3.35, 3.09 |
| Qwen3 4B, 1K text | Q4_0 | 53.7, 44.0 | 9.6, 8.4 | 51.7, 61.1 |
| Qwen3 4B, 1K text | Q4_K_M | 34.9, 31.2 | 7.9, 7.2 | 71.3, 79.0 |
| Qwen3 4B, short chat | Q4_0 | 86.0, 80.1 | 24.6, 23.6 | 5.39, 5.61 |
| Qwen3 4B, short chat | Q4_K_M | 38.9, 49.6 | 13.8, 16.1 | 9.70, 8.27 |

- **Result:** for both models and both tasks, both launches with the Q4_0 file took less time than both with the Q4_K_M file. So the rows of this phone's CPU run the Q4_0 files.
- **How much faster is less sure.** The phone was cool at the first launch (25.8 °C), and Android kept its clocks higher in that one. Launches 2 to 4 ran at the same clock limits: the 1K text took LFM3 1.7B 18.8 s with the Q4_0 file, 20.8 and 22.8 s with the other. For Qwen3 4B the same holds for launches 10 to 12: 61.1 s against 71.3 and 79.0 s. In the short chat with Qwen3 4B the limits were lower in the launches with the Q4_K_M file. [`launches.tsv`](launches.tsv) has the lowest limit of both groups of cores during each counted pass, and the battery's temperature before the launch.
- **Order of the launches** for each model and task: Q4_0, Q4_K_M, Q4_K_M, Q4_0. Each launch is a new server that answers the same request twice, 5 seconds apart. The phone rests for 45 seconds after each launch.
- **Right answers** to the same 300 questions (records in [`results/school-maths`](../../school-maths)): LFM3 1.7B 268 with the Q4_0 file and 267 with the Q4_K_M file, Qwen3 4B 282 and 284.

What ran:

| public file | sha256 |
|---|---|
| https://github.com/ggml-org/llama.cpp/releases/download/b13368/llama-b13368-bin-android-arm64-snapdragon.tar.gz | `dcce19413c25b302410848bd38c3ca2af44839f4fb72933778870e914fdd83af` |
| https://huggingface.co/bartowski/LFM3-1.7B-GGUF/blob/84239ce4c75a9b3f410a7bf44fd661e9abda26e5/LFM3-1.7B-Q4_0.gguf | `403eece15abd461b20d4b6a951a4bad2c00f90d625481df19c6af4b22161c765` |
| https://huggingface.co/LiquidAI/LFM3-1.7B-GGUF/blob/b3f2ae5d73cd3c91bf40e8ba752c648aa05dffdf/LFM3-1.7B-Q4_K_M.gguf | `3793e1e6e2266919d6e015287221b41100175a98eddaba92e111aed3b05c93c4` |
| https://huggingface.co/mlboydaisuke/edge-llm-bench-files/blob/5dcdd4e482ef17ab5eb069343dcfff6e43905781/Qwen3-4B/Qwen3-4B-Q4_0-pure.gguf | `30c0bdbc1ccb8bac35b958281dc0fab1b8f975fb0fc1391096f5d6d2f953731b` |
| https://huggingface.co/unsloth/Qwen3-4B-GGUF/blob/9b5c4f3506ac99d74e59ecd9aa9abb05537b7f59/Qwen3-4B-Q4_K_M.gguf | `f6f851777709861056efcdad3af01da38b31223a3ba26e61a4f8bf3a2195813a` |

Options of `llama-server`: `-t 4 -c 2048 -n 256 --temp 0 --top-p 1 -ngl 0 --device none -np 1 --no-cache-prompt --cache-ram 0 --ctx-checkpoints 0 --no-context-shift --spec-type none` (`-n 128` for the short chat). The requests are those of the weekly rows.
