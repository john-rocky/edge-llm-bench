# ExecuTorch 1.6.0 on the CPU of a Mac Studio (M4 Max): 16, 12 or 8 threads

Mac Studio (M4 Max, 12 fast and 4 slow cores), 2026-12-28. A trial of settings: its launches compare with each other only.

ExecuTorch takes 16 threads here by itself, one per core. Its guide says to consider half of the cores ([`using-executorch-faqs.md`](https://github.com/pytorch/executorch/blob/v1.6.0/docs/source/using-executorch-faqs.md)). Each line is the middle of three launches:

| model | task | threads | prompt, tok/s | reply, tok/s | first token, s | whole task, s |
|---|---|---|---|---|---|---|
| Qwen3 0.6B | 1K text | 16 | 1,587 | 64.4 | 0.854 | 4.82 |
| Qwen3 0.6B | 1K text | 12 | 1,445 | 67.1 | 0.938 | 4.71 |
| Qwen3 0.6B | 1K text | 8 | 1,435 | 74.3 | 0.944 | 4.37 |
| Qwen3 0.6B | short chat | 16 | 475 | 106.1 | 0.040 | 1.24 |
| Qwen3 0.6B | short chat | 12 | 559 | 124.6 | 0.034 | 1.05 |
| Qwen3 0.6B | short chat | 8 | 760 | 155.3 | 0.025 | 0.84 |
| Qwen3 1.7B | 1K text | 16 | 777 | 48.8 | 1.743 | 7.00 |
| Qwen3 1.7B | 1K text | 12 | 862 | 53.6 | 1.572 | 6.48 |
| Qwen3 1.7B | 1K text | 8 | 692 | 59.6 | 1.958 | 6.25 |
| Qwen3 1.7B | short chat | 16 | 352 | 73.5 | 0.054 | 1.78 |
| Qwen3 1.7B | short chat | 12 | 404 | 81.8 | 0.047 | 1.61 |
| Qwen3 1.7B | short chat | 8 | 442 | 100.0 | 0.043 | 1.31 |
| Qwen3 4B | 1K text | 16 | 351 | 27.1 | 3.856 | 13.26 |
| Qwen3 4B | 1K text | 12 | 354 | 30.1 | 3.823 | 12.35 |
| Qwen3 4B | 1K text | 8 | 286 | 29.9 | 4.730 | 13.21 |
| Qwen3 4B | short chat | 16 | 202 | 43.1 | 0.094 | 3.04 |
| Qwen3 4B | short chat | 12 | 221 | 47.7 | 0.086 | 2.74 |
| Qwen3 4B | short chat | 8 | 213 | 55.7 | 0.089 | 2.41 |

- **Answer by the rule for settings** ([`fairness-rules.md`](../../../methodology/fairness-rules.md), 16.8): against 16 threads, both 8 and 12 are "not slower" for every model and task, and each of the three models has a task that takes more than 5 % less time. For this case the line written before the runs takes the count with the smaller product of the six whole-task times. That is 8, so the rows of this Mac run with 8 threads.
- **8 against 16 threads:** the whole task took 9, 11 and 0.4 % less time in the 1K text (0.6B, 1.7B, 4B) and 32, 26 and 21 % less in the short chat.
- **What gets worse:** with 8 threads the 1K text is read 10, 11 and 18 % more slowly, and the first token comes 0.09, 0.22 and 0.87 s later.
- **12 against 8 threads:** the whole task took 4 to 25 % more time, but 6.5 % less in the 1K text of Qwen3 4B.
- **The whole task** is the prompt and the reply of one pass. Loading the model and the pass that warms it up come before it and are not in it. The 1K text has 1,355 tokens of prompt, the short chat 19. Memory was not measured.
- **Order:** for every model and task nine launches in turns, for example 16, 12, 8, 12, 8, 16, 8, 16, 12 threads. Each launch loads the model, makes one pass to warm up and times the next one. [`launches.tsv`](launches.tsv) has all 54.
- **Answers:** all nine launches of a model and task wrote the same text. As in the weekly rows it is the thinking of the model, cut at the limit (256 tokens, 128 in the short chat). So the four short questions of the answer check were asked too, with 8 and with 16 threads and thinking off. All three files answered all four rightly with both counts, word for word the same ([`results/answer-check/2026-12-28`](../../answer-check/2026-12-28)).

What ran (sha256):

| file | sha256 |
|---|---|
| `llama_main`, as in [`SHA256SUMS`](../../../releases/records/macos-executorch-v1.6.0/executorch-v1.6.0-macos-arm64-xnnpack/SHA256SUMS) | `ef78a726ddec2e4d221049b3e2bd604a071cb5aa1899ccaab4981ac37d37646c` |
| `Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte` | `2517e337fbe6da0850a9bc1dfbe015690def3aedc362534429744735e9e110a3` |
| `Qwen3-1.7B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte` | `76b68b2c2735f3808aff9f13bde07043fda24aad2be774aa1ff3d2ea750b553d` |
| `Qwen3-4B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte` | `3eaddfbb49027f99d1b192abc3ddfb55ded6772a88fdde85c3042573e4dabdfa` |

Options: `--temperature 0 --max_new_tokens 256 --warmup` (128 in the short chat), and `--cpu_threads 16`, `12` or `8`.
